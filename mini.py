"""Mini: the silent capturing side of Homeostat.

Runs in the background with no window, no sounds and no notifications.
  F6  take a screenshot (silently) into the current batch, with the app,
      window title and page URL that were in front
  F7  send the batch to the Ultra; the answer arrives on Telegram (watch) and
      in this Mac's clipboard. The next F6 starts a new batch. With "Send
      answers to Telegram" off in the menu bar icon, only the clipboard and
      the bubble get it.
  F3  show the answers in a small bubble on this Mac (newest first, ‹ › for
      earlier ones, kept in data/answers); F3 again hides it.
  F9  attach a typed directive to the current batch (small native text box)

If the Ultra cannot be reached, the batch is processed here instead, so an
answer always comes back. Delivered batches are moved to data/sent.
Batches that could not be sent or processed stay in data/outbox and are
retried at the next start.
"""
from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

import link

log = logging.getLogger("homeostat.mini")

BROWSER_URL_SCRIPTS = {
    "com.apple.Safari": 'tell application "Safari" to return URL of front document',
    "com.google.Chrome": 'tell application "Google Chrome" to return URL of active tab of front window',
    "com.brave.Browser": 'tell application "Brave Browser" to return URL of active tab of front window',
    "com.microsoft.edgemac": 'tell application "Microsoft Edge" to return URL of active tab of front window',
    "company.thebrowser.Browser": 'tell application "Arc" to return URL of active tab of front window',
}


# ---------------------------------------------------------------------------
# Sensing
# ---------------------------------------------------------------------------
def front_context() -> Dict[str, str]:
    """App, window title and (for browsers) URL of what is in front."""
    ctx: Dict[str, str] = {"captured_at": datetime.now().isoformat(timespec="seconds")}
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        ctx["app"] = str(app.localizedName() or "")
        bundle = str(app.bundleIdentifier() or "")
        pid = int(app.processIdentifier())
    except Exception:
        return ctx
    try:
        import Quartz
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        for w in windows:
            if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                title = str(w.get("kCGWindowName") or "")
                if title:
                    ctx["window"] = title
                    break
    except Exception:
        pass
    script = BROWSER_URL_SCRIPTS.get(bundle)
    if script:
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True,
                                 text=True, timeout=1.5)
            url = out.stdout.strip()
            if url.startswith(("http://", "https://", "file://")):
                ctx["url"] = url
        except Exception:
            pass
    return ctx


def screenshot(path: Path) -> None:
    """Silent capture of the main display (-x: no shutter sound). The first
    capture after the agent starts can fail while macOS checks the Screen
    Recording permission: try again before giving up, so no F6 is lost."""
    for attempt in range(3):
        r = subprocess.run(["screencapture", "-x", "-m", "-t", "png", str(path)],
                           capture_output=True, timeout=15)
        if r.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return
        time.sleep(0.7)
    raise RuntimeError("screencapture produced no image (Screen Recording permission?)")


def ask_directive() -> Optional[str]:
    """Small native text box. Returns the text, '' to clear, None if cancelled."""
    script = ('display dialog "Directive for this batch (empty = clear):" default answer "" '
              'with title "Homeostat" buttons {"Cancel", "OK"} default button "OK" '
              'giving up after 120')
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if out.returncode != 0 or "gave up:true" in out.stdout:
        return None
    marker = "text returned:"
    if marker not in out.stdout:
        return None
    return out.stdout.split(marker, 1)[1].split(", gave up:", 1)[0].strip()


def to_clipboard(text: str) -> None:
    subprocess.run(["pbcopy"], input=text, text=True, timeout=10)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------
KEEP_ANSWERS = 200       # answers kept for the bubble's history


class MiniAgent:
    def __init__(self, outbox: Path,
                 client: Optional[link.UltraClient] = None,
                 capture: Callable[[Path], None] = screenshot,
                 context: Callable[[], Dict[str, str]] = front_context,
                 local_processor: Optional[Callable[[Path], dict]] = None,
                 clipboard: Callable[[str], None] = to_clipboard,
                 alert: Optional[Callable[[str], None]] = None):
        self.outbox = outbox
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.client = client or link.UltraClient()
        self.capture = capture
        self.context = context
        self.local_processor = local_processor or _process_locally
        self.clipboard = clipboard
        self.alert = alert or _telegram_alert
        self.batch: Optional[Path] = None
        self.lock = threading.Lock()
        self.actions: "queue.Queue[str]" = queue.Queue()
        self.senders: list = []
        self.status_path: Optional[Path] = None   # data/status.json when the icon runs

    # -- batch on disk -------------------------------------------------------
    def _manifest(self, batch: Path) -> dict:
        p = batch / "manifest.json"
        return json.loads(p.read_text()) if p.exists() else {"shots": [], "directive": None}

    def _save_manifest(self, batch: Path, manifest: dict) -> None:
        tmp = batch / "manifest.tmp"
        tmp.write_text(json.dumps(manifest, indent=1))
        tmp.replace(batch / "manifest.json")

    # -- actions -------------------------------------------------------------
    def on_capture(self) -> None:
        ctx = self.context()          # what is in front, before anything changes
        with self.lock:
            if self.batch is None:
                self.batch = self.outbox / link.new_job_id()
                self.batch.mkdir(parents=True)
            batch = self.batch
            manifest = self._manifest(batch)
            name = f"shot-{len(manifest['shots']) + 1}.png"
            self.capture(batch / name)
            manifest["shots"].append({"file": name, **ctx})
            self._save_manifest(batch, manifest)
            shots = len(manifest["shots"])
        self.status(shots=shots)
        log.info("captured %s/%s app=%s url=%s", batch.name, name, ctx.get("app"), ctx.get("url"))

    def on_directive(self, text: Optional[str] = None) -> None:
        if text is None:
            text = ask_directive()
        if text is None:
            return
        with self.lock:
            if self.batch is None:
                self.batch = self.outbox / link.new_job_id()
                self.batch.mkdir(parents=True)
            manifest = self._manifest(self.batch)
            manifest["directive"] = text or None
            self._save_manifest(self.batch, manifest)
        log.info("directive %s", "cleared" if not text else "set")

    def on_send(self) -> Optional[threading.Thread]:
        with self.lock:
            batch, self.batch = self.batch, None
        if batch is None or not self._manifest(batch)["shots"]:
            log.info("F7 with no screenshots: nothing to send")
            return None
        if not telegram_on():
            manifest = self._manifest(batch)
            manifest["send"] = False          # answers only to the clipboard and the bubble
            self._save_manifest(batch, manifest)
        (batch / "sealed").touch()
        t = threading.Thread(target=self._deliver, args=(batch,), name=f"send-{batch.name}",
                             daemon=True)
        self.senders.append(t)
        t.start()
        self.status(shots=0, error=None)
        return t

    # -- delivery ------------------------------------------------------------
    def _deliver(self, batch: Path) -> None:
        try:
            self._deliver_batch(batch)
        finally:
            self.senders = [t for t in self.senders if t is not threading.current_thread()]
            self.status()

    def _deliver_batch(self, batch: Path) -> None:
        try:
            reachable = bool(self.client.find())
            self.status(ultra=reachable)
            if reachable:
                job_id = self.client.submit(batch)
                log.info("batch %s -> Ultra job %s", batch.name, job_id)
                self._archive(batch)            # the Ultra has it now
                st = self.client.wait(job_id)
                if st.get("status") == "done":
                    if st.get("clipboard"):
                        self.clipboard(st["clipboard"])
                    self._remember(st)
                    log.info("job %s done (%s)", job_id, st.get("kind"))
                else:
                    log.warning("job %s ended with %s", job_id, st)
                    if st.get("status") == "error":
                        self.status(error=str(st.get("error", ""))[:200])
                        self.alert(f"Ultra could not process the batch: {st.get('error', '')[:200]}")
                return
            log.info("Ultra not reachable (%s): processing %s here",
                     self.client.last_error, batch.name)
            result = self.local_processor(batch)
            if result.get("clipboard"):
                self.clipboard(result["clipboard"])
            self._remember(result)
            self._archive(batch)
        except Exception as e:
            log.exception("delivery of %s failed; kept for retry", batch.name)
            self.status(error=f"batch kept for retry: {type(e).__name__}")
            self.alert(f"Batch kept on the Mini for retry: {type(e).__name__}: {str(e)[:150]}")

    # -- the last answer, for the F3 bubble ---------------------------------
    @property
    def last_answer_path(self) -> Path:
        return self.outbox.parent / "last_answer.json"

    def _remember(self, result: dict) -> None:
        text = result.get("answer_text") or result.get("digest") or ""
        if not text:
            return
        now = datetime.now()
        answer = {"title": result.get("title") or "", "kind": result.get("kind") or "",
                  "date": now.strftime("%Y-%m-%d"), "at": now.strftime("%H:%M"), "text": text,
                  "telegram_error": result.get("telegram_error")}
        data = json.dumps(answer, ensure_ascii=False)
        tmp = self.last_answer_path.with_suffix(".tmp")
        tmp.write_text(data)
        tmp.replace(self.last_answer_path)
        history = self.last_answer_path.parent / "answers"     # the bubble's ‹ ›
        history.mkdir(exist_ok=True)
        (history / f"{now.strftime('%Y%m%d-%H%M%S-%f')}.json").write_text(data)
        for old in sorted(history.glob("*.json"))[:-KEEP_ANSWERS]:
            old.unlink(missing_ok=True)
        self.status(last=" · ".join(x for x in (answer["at"], answer["title"]) if x),
                    unread=True, error=None)
        if result.get("telegram_error"):
            log.warning("Telegram failed (%s): the answer is on the clipboard and in fn+F3",
                        result["telegram_error"])

    def on_show(self) -> None:
        """fn+F3: show the last answer in a bubble; again: hide it (bubble.py
        toggles, so the menu bar item and the key share one bubble)."""
        if not self.last_answer_path.exists():
            log.info("fn+F3: no answer yet")
            return
        import sys
        subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("bubble.py")), str(self.last_answer_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # -- the menu bar icon ---------------------------------------------------
    def status(self, **fields) -> None:
        if self.status_path is None:
            return
        import menubar
        alive = [t for t in self.senders if t.is_alive()]
        menubar.set_status(self.status_path, **{"role": "mini", "sending": len(alive), **fields})

    def _archive(self, batch: Path) -> None:
        """Move a delivered batch to data/sent/ so its screenshots (and the
        local result.json) can be checked later."""
        sent = self.outbox.parent / "sent"
        sent.mkdir(exist_ok=True)
        try:
            (batch / "sealed").unlink(missing_ok=True)
            batch.rename(sent / batch.name)
            log.info("batch kept in %s", sent / batch.name)
        except OSError:
            link.remove_job(batch)

    def watch_ultra(self, every: float = 60.0) -> threading.Thread:
        """Re-check the Ultra once a minute, so the menu bar says whether it is
        connected even when it is switched on or off between batches. Uses its
        own client: a send in progress keeps its connection untouched."""
        probe = link.UltraClient(urls=self.client.urls, secret=self.client.secret)

        def loop() -> None:
            was = None
            while True:
                time.sleep(every)
                try:
                    now = bool(probe.find())
                except Exception:
                    now = False
                if now != was:
                    log.info("Ultra %s", "connected" if now else f"not reachable ({probe.last_error})")
                    was = now
                self.status(ultra=now)

        t = threading.Thread(target=loop, name="ultra-watch", daemon=True)
        t.start()
        return t

    def resend_pending(self) -> None:
        for batch in sorted(p for p in self.outbox.iterdir() if p.is_dir()):
            if (batch / "sealed").exists():
                log.info("retrying pending batch %s", batch.name)
                t = threading.Thread(target=self._deliver, args=(batch,), daemon=True)
                t.start()
                self.senders.append(t)

    # -- hotkeys -------------------------------------------------------------
    def handle(self, action: str) -> None:
        """Called from the hotkey tap: never block it."""
        self.actions.put(action)

    def run_actions(self) -> None:
        while True:
            action = self.actions.get()
            try:
                if action == "capture":
                    self.on_capture()
                elif action == "process":
                    self.on_send()
                elif action == "directive":
                    self.on_directive()
                elif action == "show":
                    self.on_show()
            except Exception:
                log.exception("action %s failed", action)


def _process_locally(batch: Path) -> dict:
    import ultra
    return ultra.process_job(batch, send=True, log=log.info)


def telegram_on() -> bool:
    """The menu bar's "Send answers to Telegram" (on unless turned off)."""
    import menubar
    return menubar.setting("telegram", True) is not False


def _telegram_alert(text: str) -> None:
    if not telegram_on():
        return                      # quiet mode: the icon shows the problem instead
    try:
        import delivery
        tg = delivery.Telegram()
        if tg.configured:
            tg.send_html("⚠️ Homeostat: " + delivery.esc(text))
    except Exception:
        log.exception("alert failed")
