"""Mini <-> Ultra link: a real HTTP service on localhost, a stub processor
in place of the language model, and a Mini agent with fake capture.

Run: PYTHONPATH=. venv/bin/python -m pytest tests/test_link.py -q
"""
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

import link
import mini

SECRET = "test-secret-0123456789abcdef"


def _png(path: Path, shade: int) -> None:
    Image.new("RGB", (40, 30), (shade, shade, shade)).save(path)


class Recorder:
    """Stub processor: records the job it saw, returns a fixed result."""

    def __init__(self, delay=0.0, fail=False):
        self.jobs = []
        self.delay, self.fail = delay, fail

    def __call__(self, job_dir: Path) -> dict:
        time.sleep(self.delay)
        manifest = json.loads((job_dir / "manifest.json").read_text())
        self.jobs.append(manifest)
        if self.fail:
            raise RuntimeError("model unavailable")
        return {"kind": "research", "digest": f"{len(manifest['shots'])} shots",
                "clipboard": "the answer", "sent": 1}


@pytest.fixture
def ultra(tmp_path):
    rec = Recorder()
    service = link.UltraService(tmp_path / "jobs", rec, secret=SECRET)
    httpd = link.serve(service, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield url, rec, service
    httpd.shutdown()


def test_requests_without_the_secret_are_refused(ultra):
    url, _, _ = ultra
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "/health", timeout=5)
    assert e.value.code == 401
    assert link.UltraClient([url], secret="wrong-secret-xxxxxxxx").find() is None


def test_client_tries_addresses_in_order(ultra):
    url, _, _ = ultra
    client = link.UltraClient(["http://127.0.0.1:9", url], secret=SECRET)
    assert client.find() == url


def test_mini_batch_reaches_ultra_and_answer_lands_in_clipboard(ultra, tmp_path):
    url, rec, _ = ultra
    clip = []
    shades = iter([10, 120, 240])
    agent = mini.MiniAgent(
        tmp_path / "outbox", client=link.UltraClient([url], secret=SECRET),
        capture=lambda p: _png(p, next(shades)),
        context=lambda: {"app": "Safari", "url": "https://arxiv.org/abs/1"},
        clipboard=clip.append, alert=lambda m: pytest.fail(m))

    agent.on_capture()
    agent.on_capture()
    agent.on_directive("compare with the blog")
    agent.on_send().join(timeout=20)

    assert clip == ["the answer"]
    assert len(rec.jobs) == 1
    job = rec.jobs[0]
    assert [s["file"] for s in job["shots"]] == ["shot-1.png", "shot-2.png"]
    assert job["shots"][0]["url"] == "https://arxiv.org/abs/1"
    assert job["directive"] == "compare with the blog"
    assert list((tmp_path / "outbox").iterdir()) == []    # the Mini keeps nothing

    # The next F6 starts a new batch.
    agent.on_capture()
    agent.on_send().join(timeout=20)
    assert len(rec.jobs) == 2 and len(rec.jobs[1]["shots"]) == 1


def test_unreachable_ultra_falls_back_to_local_processing(tmp_path):
    clip, local = [], []
    agent = mini.MiniAgent(
        tmp_path / "outbox", client=link.UltraClient(["http://127.0.0.1:9"], secret=SECRET),
        capture=lambda p: _png(p, 50), context=lambda: {"app": "Preview"},
        local_processor=lambda b: local.append(b.name) or {"clipboard": "local answer"},
        clipboard=clip.append, alert=lambda m: pytest.fail(m))
    agent.on_capture()
    agent.on_send().join(timeout=20)
    assert len(local) == 1 and clip == ["local answer"]
    assert list((tmp_path / "outbox").iterdir()) == []


def test_failed_batch_is_kept_and_retried_at_next_start(tmp_path):
    alerts = []

    def broken(_):
        raise RuntimeError("no network, no model")

    agent = mini.MiniAgent(
        tmp_path / "outbox", client=link.UltraClient([], secret=SECRET),
        capture=lambda p: _png(p, 50), context=dict,
        local_processor=broken, clipboard=lambda t: None, alert=alerts.append)
    agent.on_capture()
    agent.on_send().join(timeout=20)
    kept = list((tmp_path / "outbox").iterdir())
    assert len(kept) == 1 and (kept[0] / "sealed").exists() and alerts

    clip = []
    agent2 = mini.MiniAgent(
        tmp_path / "outbox", client=link.UltraClient([], secret=SECRET),
        capture=lambda p: None, context=dict,
        local_processor=lambda b: {"clipboard": "recovered"},
        clipboard=clip.append, alert=lambda m: pytest.fail(m))
    agent2.resend_pending()
    for t in agent2.senders:
        t.join(timeout=20)
    assert clip == ["recovered"]


def test_interrupted_jobs_are_recovered_when_ultra_restarts(tmp_path):
    jobs = tmp_path / "jobs"
    job = jobs / "20261208-200000-abcdef"
    link.unpack_job({"shots": [{"file": "x.png", "png_b64": ""}]}, job)
    link._write_status(job, status="processing")
    rec = Recorder()
    service = link.UltraService(jobs, rec, secret=SECRET)
    service.queue.join()
    assert link.read_status(job)["status"] == "done"
    assert len(rec.jobs) == 1


def test_processing_error_is_reported(ultra, tmp_path):
    url, rec, _ = ultra
    rec.fail = True
    alerts = []
    agent = mini.MiniAgent(
        tmp_path / "outbox", client=link.UltraClient([url], secret=SECRET),
        capture=lambda p: _png(p, 90), context=dict,
        clipboard=lambda t: pytest.fail("no clipboard on error"), alert=alerts.append)
    agent.on_capture()
    agent.on_send().join(timeout=20)
    assert alerts and "model unavailable" in alerts[0]


def test_mini_remembers_the_last_answer_for_the_bubble(tmp_path):
    import json, mini
    agent = mini.MiniAgent(tmp_path / "outbox", client=link.UltraClient(urls=[], secret="x" * 16),
                           clipboard=lambda t: None, alert=lambda t: None)
    agent._remember({"title": "Quiz", "kind": "research", "answer_text": "1C 2A\n\nfull answer",
                     "telegram_error": "Telegram sendMessage failed: ConnectionResetError"})
    saved = json.loads(agent.last_answer_path.read_text())
    assert saved["text"].startswith("1C 2A") and saved["title"] == "Quiz" and saved["telegram_error"]
    agent._remember({"title": "Code", "kind": "exam", "answer_text": "✓ code"})
    history = sorted((tmp_path / "answers").glob("*.json"))
    assert [json.loads(p.read_text())["title"] for p in history] == ["Quiz", "Code"]


def test_telegram_off_in_the_menu_marks_the_batch(tmp_path, monkeypatch):
    import mini
    monkeypatch.setattr(mini, "telegram_on", lambda: False)
    agent = mini.MiniAgent(tmp_path / "outbox", client=link.UltraClient(urls=[], secret="x" * 16),
                           capture=lambda p: _png(p, 90), context=dict,
                           local_processor=lambda b: {"digest": "ok"},
                           clipboard=lambda t: None, alert=lambda t: None)
    agent.on_capture()
    batch = agent.batch
    agent.on_send().join(timeout=20)
    manifest = json.loads((tmp_path / "sent" / batch.name / "manifest.json").read_text())
    assert manifest["send"] is False


def test_mini_rechecks_the_ultra_for_the_menu(tmp_path, monkeypatch):
    import mini
    agent = mini.MiniAgent(tmp_path / "outbox", client=link.UltraClient(urls=[], secret="x" * 16),
                           clipboard=lambda t: None, alert=lambda t: None)
    agent.status_path = tmp_path / "status.json"
    monkeypatch.setattr(link.UltraClient, "find", lambda self, timeout=2.0: "http://studio:8765")
    agent.watch_ultra(every=0.05)
    time.sleep(0.3)
    assert json.loads(agent.status_path.read_text())["ultra"] is True
