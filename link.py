"""Link between the capturing Mac (Mini) and the processing Mac (Ultra).

Ultra side: a small HTTP service (standard library only) that accepts a job
(screenshots + per-shot context), queues it on disk, processes jobs one at a
time with ultra.process_job, and reports the result. Jobs survive restarts:
anything queued or interrupted is picked up again when the service starts.

Mini side: a client that finds the Ultra (tries each configured address),
submits a job folder and waits for the result.

Every request carries the pairing secret (HOMEOSTAT_PAIR_SECRET, identical on
both machines) in the X-Homeostat-Secret header; requests without it are
refused. Addresses come from HOMEOSTAT_ULTRA_URLS, comma separated, tried in
order, e.g. "http://Mac-Studio.local:8765,http://mac-studio.tailnet.ts.net:8765".
"""
from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import queue
import secrets
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional

DEFAULT_PORT = int(os.getenv("HOMEOSTAT_PORT", "8765"))
MAX_BODY_BYTES = 300 * 1024 * 1024
SECRET_HEADER = "X-Homeostat-Secret"
log = logging.getLogger("homeostat.link")


def pair_secret() -> str:
    return (os.getenv("HOMEOSTAT_PAIR_SECRET") or "").strip().strip("'\"")


def new_job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


# ---------------------------------------------------------------------------
# Job folders
# ---------------------------------------------------------------------------
def pack_job(job_dir: Path) -> dict:
    """Job folder -> JSON payload (screenshots inlined as base64)."""
    manifest = json.loads((job_dir / "manifest.json").read_text())
    shots = []
    for s in manifest.get("shots", []):
        shots.append({**s, "png_b64": base64.b64encode((job_dir / s["file"]).read_bytes()).decode()})
    return {"directive": manifest.get("directive"), "send": manifest.get("send", True),
            "shots": shots}


def unpack_job(payload: dict, job_dir: Path) -> None:
    job_dir.mkdir(parents=True, exist_ok=False)
    shots = []
    for n, s in enumerate(payload.get("shots") or [], start=1):
        name = f"shot-{n}.png"
        (job_dir / name).write_bytes(base64.b64decode(s["png_b64"]))
        shots.append({k: v for k, v in s.items() if k not in ("png_b64", "file")} | {"file": name})
    if not shots:
        raise ValueError("job has no screenshots")
    (job_dir / "manifest.json").write_text(json.dumps(
        {"directive": payload.get("directive"), "send": payload.get("send", True),
         "shots": shots}, indent=1))


def _write_status(job_dir: Path, **fields) -> None:
    path = job_dir / "status.json"
    status = json.loads(path.read_text()) if path.exists() else {}
    status.update(fields, updated_at=datetime.now().isoformat(timespec="seconds"))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, indent=1))
    tmp.replace(path)


def read_status(job_dir: Path) -> dict:
    path = job_dir / "status.json"
    return json.loads(path.read_text()) if path.exists() else {}


# ---------------------------------------------------------------------------
# Ultra: service
# ---------------------------------------------------------------------------
class UltraService:
    """Owns the on-disk queue and the single worker that processes jobs."""

    def __init__(self, jobs_root: Path, processor: Callable[[Path], dict],
                 secret: Optional[str] = None,
                 on_state: Optional[Callable[..., None]] = None):
        self.on_state = on_state or (lambda **_: None)   # e.g. the menu bar icon
        self.jobs_root = jobs_root
        self.jobs_root.mkdir(parents=True, exist_ok=True)
        self.processor = processor
        self.secret = secret if secret is not None else pair_secret()
        if len(self.secret) < 16:
            raise RuntimeError("HOMEOSTAT_PAIR_SECRET is missing or too short (16+ characters)")
        self.queue: "queue.Queue[str]" = queue.Queue()
        self._worker = threading.Thread(target=self._work, name="ultra-worker", daemon=True)
        self._recover()
        self._worker.start()

    def _recover(self) -> None:
        """Re-queue jobs a previous run did not finish (homeostatic restart)."""
        for job_dir in sorted(p for p in self.jobs_root.iterdir() if p.is_dir()):
            st = read_status(job_dir)
            if st.get("status") in ("queued", "processing"):
                _write_status(job_dir, status="queued", note="recovered after restart")
                self.queue.put(job_dir.name)
                log.info("recovered job %s", job_dir.name)

    def submit(self, payload: dict) -> dict:
        job_id = new_job_id()
        job_dir = self.jobs_root / job_id
        unpack_job(payload, job_dir)
        _write_status(job_dir, status="queued", received_at=datetime.now().isoformat(timespec="seconds"),
                      shots=len(payload.get("shots") or []))
        self.queue.put(job_id)
        log.info("job %s received (%d shots)", job_id, len(payload.get("shots") or []))
        return {"job_id": job_id, "position": self.queue.qsize()}

    def status(self, job_id: str) -> Optional[dict]:
        if not job_id or "/" in job_id or ".." in job_id:
            return None
        job_dir = self.jobs_root / job_id
        return read_status(job_dir) if job_dir.is_dir() else None

    def _work(self) -> None:
        while True:
            job_id = self.queue.get()
            job_dir = self.jobs_root / job_id
            try:
                _write_status(job_dir, status="processing")
                self.on_state(working=job_id, queued=self.queue.qsize(),
                              working_shots=read_status(job_dir).get("shots", "?"))
                t0 = time.monotonic()
                result = self.processor(job_dir) or {}
                _write_status(job_dir, status="done", seconds=round(time.monotonic() - t0, 1),
                              kind=result.get("kind"), digest=result.get("digest"),
                              clipboard=result.get("clipboard"), sent=result.get("sent", 0),
                              title=result.get("title"), answer_text=result.get("answer_text"),
                              telegram_error=result.get("telegram_error"))
                log.info("job %s done in %.1fs", job_id, time.monotonic() - t0)
                self.on_state(last=" · ".join(x for x in (
                    datetime.now().strftime("%H:%M"), result.get("title") or result.get("kind")) if x))
            except Exception as e:
                log.exception("job %s failed", job_id)
                _write_status(job_dir, status="error", error=f"{type(e).__name__}: {e}")
            finally:
                self.on_state(working=None, queued=self.queue.qsize())
                self.queue.task_done()

    def authorized(self, header_value: Optional[str]) -> bool:
        return bool(header_value) and hmac.compare_digest(header_value, self.secret)


def make_handler(service: UltraService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Homeostat/1"

        def log_message(self, fmt, *args):  # route to logging, not stderr
            log.debug("%s %s", self.address_string(), fmt % args)

        def _reply(self, code: int, obj: dict) -> None:
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _guard(self) -> bool:
            if not service.authorized(self.headers.get(SECRET_HEADER)):
                self._reply(401, {"error": "unauthorized"})
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            if self.path == "/health":
                return self._reply(200, {"ok": True, "host": socket.gethostname(),
                                         "queued": service.queue.qsize()})
            if self.path.startswith("/jobs/"):
                st = service.status(self.path[len("/jobs/"):])
                return self._reply(200, st) if st is not None else self._reply(404, {"error": "no such job"})
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            if self.path != "/jobs":
                return self._reply(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                return self._reply(413, {"error": "bad size"})
            try:
                payload = json.loads(self.rfile.read(length))
                return self._reply(202, service.submit(payload))
            except Exception as e:
                return self._reply(400, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def serve(service: UltraService, host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    httpd.daemon_threads = True
    return httpd


# ---------------------------------------------------------------------------
# Mini: client
# ---------------------------------------------------------------------------
def ultra_urls() -> List[str]:
    raw = os.getenv("HOMEOSTAT_ULTRA_URLS", "")
    return [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]


class UltraClient:
    def __init__(self, urls: Optional[List[str]] = None, secret: Optional[str] = None):
        self.urls = urls if urls is not None else ultra_urls()
        self.secret = secret if secret is not None else pair_secret()
        self.base: Optional[str] = None
        self.last_error = ""

    def _call(self, base: str, method: str, path: str, body: Optional[bytes] = None,
              timeout: float = 10.0) -> dict:
        req = urllib.request.Request(base + path, data=body, method=method,
                                     headers={SECRET_HEADER: self.secret,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def find(self, timeout: float = 2.0) -> Optional[str]:
        """First configured address that answers, or None."""
        self.last_error = "no Ultra address configured (HOMEOSTAT_ULTRA_URLS)" if not self.urls else ""
        for base in self.urls:
            try:
                if self._call(base, "GET", "/health", timeout=timeout).get("ok"):
                    self.base = base
                    self.last_error = ""
                    return base
                self.last_error = f"{base}: unexpected /health answer"
            except Exception as e:
                self.last_error = f"{base}: {type(e).__name__}: {str(e)[:120]}"
        self.base = None
        return None

    def submit(self, job_dir: Path) -> str:
        if not self.base and not self.find():
            raise ConnectionError("Ultra not reachable")
        body = json.dumps(pack_job(job_dir)).encode()
        return self._call(self.base, "POST", "/jobs", body, timeout=120)["job_id"]

    def wait(self, job_id: str, timeout: float = 1800, poll: float = 2.0) -> dict:
        deadline = time.monotonic() + timeout
        failures = 0
        while time.monotonic() < deadline:
            try:
                st = self._call(self.base, "GET", f"/jobs/{job_id}")
                failures = 0
                if st.get("status") in ("done", "error"):
                    return st
            except (urllib.error.URLError, OSError):
                failures += 1
                if failures >= 3 and not self.find():
                    time.sleep(min(30, poll * failures))
            time.sleep(poll)
        return {"status": "timeout"}


def remove_job(job_dir: Path) -> None:
    shutil.rmtree(job_dir, ignore_errors=True)
