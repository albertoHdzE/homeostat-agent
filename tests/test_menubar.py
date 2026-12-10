"""Menu bar icon: status file and what the icon shows (no AppKit needed)."""
import menubar


def test_status_merges_and_icon_follows_the_batch(tmp_path):
    path = tmp_path / "status.json"
    menubar.set_status(path, role="mini", shots=0, sending=0, ultra=True)
    menubar.set_status(path, shots=3)
    import json
    st = json.loads(path.read_text())
    symbol, text, lines = menubar.describe(st)
    assert (symbol, text) == ("circle.hexagongrid.fill", "3")
    assert "Mac Studio connected" in lines
    symbol, text, _ = menubar.describe({**st, "shots": 0, "sending": 1})
    assert (symbol, text) == ("arrow.up.circle", "")


def test_ultra_shows_work():
    symbol, _, lines = menubar.describe({"role": "ultra", "working": "j1", "working_shots": 5,
                                         "queued": 1, "last": "17:42 · Quiz"})
    assert symbol == "gearshape.2"
    assert lines[0].startswith("Working") and "Last: 17:42 · Quiz" in lines
