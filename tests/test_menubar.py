"""Menu bar icon: status file and what the icon shows (no AppKit needed)."""
import menubar


def test_status_merges_and_icon_follows_the_batch(tmp_path):
    path = tmp_path / "status.json"
    menubar.set_status(path, role="mini", shots=0, sending=0, ultra=True)
    menubar.set_status(path, shots=3)
    import json
    st = json.loads(path.read_text())
    v = menubar.describe(st)
    assert (v["symbol"], v["text"], v["pulse"]) == ("circle.hexagongrid.fill", "3", False)
    assert "Mac Studio: reached at the last check" in v["lines"]
    v = menubar.describe({**st, "shots": 0, "sending": 1})
    assert v["pulse"] and v["text"] == ""
    v = menubar.describe({**st, "shots": 0, "unread": True})
    assert v["text"] == "•" and not v["pulse"]


def test_ultra_shows_work():
    v = menubar.describe({"role": "ultra", "working": "j1", "working_shots": 5,
                          "queued": 1, "last": "17:42 · Quiz"})
    assert v["pulse"]
    assert v["lines"][0].startswith("Working") and "Last: 17:42 · Quiz" in v["lines"]


def test_settings_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    assert menubar.setting("telegram", True, path) is True
    menubar.set_setting("telegram", False, path)
    assert menubar.setting("telegram", True, path) is False


def test_screen_sharing_windows_are_recognised():
    shared = ["meet.google.com is sharing your screen.", "teams.microsoft.com is sharing a window.",
              "Firefox — Sharing Indicator", "zoom share toolbar window",
              "Sharing control bar | Microsoft Teams", "You're screen sharing"]
    ordinary = ["HackerRank Feedback", ".env — homeostat-agent", "Zoom Meeting",
                "How screen sharing works - Google Search", "Notification Center"]
    assert all(menubar.SHARING_RE.search(t) for t in shared)
    assert not any(menubar.SHARING_RE.search(t) for t in ordinary)
