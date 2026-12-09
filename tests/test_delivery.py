from delivery import TELEGRAM_MAX_CHARS, compose, fit_digest


def test_digest_fits_watch_budget_in_bytes():
    lines = ["Q1: No — can't ask about any chapter of a book",
             "Q2: No fine-tuning needed; the blog is wrong",
             "Q3: 4 initial tokens kept as attention sinks",
             "Sinks absorb leftover softmax attention mass",
             "Ñandú áéíóú accented text costs more bytes here"]
    d = fit_digest("HOMEOSTAT · 4 shots · 1 topic", lines, budget=240)
    assert len(d.encode()) <= 240
    assert d.splitlines()[0] == "HOMEOSTAT · 4 shots · 1 topic"
    assert "Q1:" in d


def test_digest_counts_lines_left_out():
    d = fit_digest("H", [f"line number {n} with some words" for n in range(20)], budget=120)
    assert len(d.encode()) <= 120
    assert "more on phone" in d.splitlines()[-1]


def test_long_block_is_split_not_truncated():
    paragraph = "\n".join(f"• point {n}: " + "x" * 80 for n in range(120))
    msgs = compose("digest", ["<b>Title</b>", paragraph])
    assert all(len(m) <= TELEGRAM_MAX_CHARS for m in msgs)
    joined = "\n".join(msgs)
    for n in range(120):
        assert f"point {n}:" in joined


def test_pre_block_stays_balanced_when_split():
    code = "<pre>" + "\n".join(f"line_{n} = {n}  # " + "c" * 60 for n in range(150)) + "</pre>"
    msgs = compose("digest", [code])
    assert len(msgs) > 1
    for m in msgs:
        assert m.count("<pre>") == m.count("</pre>"), m[:80]
        assert len(m) <= TELEGRAM_MAX_CHARS


def test_fit_digest_without_header_starts_with_answers():
    d = fit_digest("", ["1C 2A 3A", "Change: Q8→A"], budget=240)
    assert d.splitlines() == ["1C 2A 3A", "Change: Q8→A"]


def test_only_the_digest_notifies_and_comes_last():
    import delivery
    tg = delivery.Telegram.__new__(delivery.Telegram)
    tg.token, tg.chat_id = "t", "1"
    sent = []
    tg._post = lambda method, data, ctype: sent.append((method, data)) or {"ok": True}
    tg.deliver("1A 2B", ["x" * 5000], attachments=[("solution.py", "print(1)")])
    flags = [b"disable_notification=true" in d
             or b'name="disable_notification"\r\n\r\ntrue' in d for _, d in sent]
    # everything silent except the last message: the digest alone
    assert len(sent) >= 4 and all(flags[:-1]) and flags[-1] is False
    assert sent[-1][0] == "sendMessage" and b"1A+2B" in sent[-1][1]


def test_post_retries_a_reset_connection(monkeypatch):
    import io, urllib.request, delivery
    calls = []
    def fake_urlopen(req, timeout=30):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionResetError(54, "Connection reset by peer")
        return io.BytesIO(b'{"ok": true}')
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(delivery.time, "sleep", lambda s: None)
    tg = delivery.Telegram.__new__(delivery.Telegram)
    tg.token, tg.chat_id = "t", "1"
    assert tg._post("sendMessage", b"", "x") == {"ok": True} and len(calls) == 3
