"""Perception layer tests on synthetic screenshots.

The fixture imitates a real research session: a browser page with a macOS
menu bar, a URL bar and a static sidebar, scrolled across three overlapping
shots (one taken twice), followed by a shot of a different page. The page
holds prose and an indented code block.

Run: venv/bin/python -m pytest tests/test_perception.py -q
"""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

import perception
from perception import perceive

SCREEN_W, SCREEN_H = 1600, 1000
VIEW_TOP = 110            # content viewport starts below the browser chrome
LINE_H = 34
SANS = "/System/Library/Fonts/Supplemental/Arial.ttf"
MONO = "/System/Library/Fonts/Menlo.ttc"

PAGE_A = (
    [f"Paragraph {n}: attention sinks keep the first tokens as anchors for stable streaming, case {n}."
     for n in range(1, 16)]
    + ["CODE:def rolling_cache(tokens, window):",
       "CODE:    sinks = tokens[:4]",
       "CODE:    if len(tokens) > window:",
       "CODE:        return sinks + tokens[-window:]",
       "CODE:    return tokens"]
    + [f"Result {n}: perplexity stays flat up to four million tokens in experiment {n}."
       for n in range(1, 16)]
)
PAGE_B = [f"Reviewer note {n}: the ablation on sink count is missing for model size {n}B."
          for n in range(1, 9)]


def _font(path, size):
    return ImageFont.truetype(path, size)


def _screen(url, page, scroll_px, sidebar):
    img = Image.new("RGB", (SCREEN_W, SCREEN_H), "white")
    d = ImageDraw.Draw(img)
    ui = _font(SANS, 18)
    body = _font(SANS, 22)
    mono = _font(MONO, 21)
    # macOS menu bar
    d.rectangle([0, 0, SCREEN_W, 26], fill=(236, 236, 236))
    d.text((12, 3), "Safari    File    Edit    View    History    Bookmarks", fill="black", font=ui)
    d.text((SCREEN_W - 190, 3), "Tue 8 Dec  19:42", fill="black", font=ui)
    # browser URL bar
    d.rectangle([0, 34, SCREEN_W, 90], fill=(245, 245, 245))
    d.text((260, 50), url, fill=(60, 60, 60), font=ui)
    # static sidebar
    for n, item in enumerate(sidebar):
        d.text((20, 130 + n * 40), item, fill=(90, 90, 90), font=ui)
    # scrolled content
    for n, line in enumerate(page):
        y = VIEW_TOP + n * LINE_H - scroll_px
        if y < VIEW_TOP or y > SCREEN_H - LINE_H:
            continue
        if line.startswith("CODE:"):
            d.text((280, y), line[5:], fill=(20, 20, 120), font=mono)
        else:
            d.text((280, y), line, fill="black", font=body)
    return img


@pytest.fixture(scope="module")
def session(tmp_path_factory):
    out = tmp_path_factory.mktemp("shots")
    side_a = ["Contents", "Abstract section", "Method section", "Experiments section"]
    side_b = ["Contents", "Reviews panel", "Discussion panel"]
    url_a = "arxiv.org/abs/2309.17453  Efficient Streaming Language Models"
    url_b = "openreview.net/forum?id=NG7sS51zVF  Reviews"
    frames = [
        _screen(url_a, PAGE_A, 0, side_a),
        _screen(url_a, PAGE_A, 420, side_a),
        _screen(url_a, PAGE_A, 840, side_a),
        _screen(url_a, PAGE_A, 840, side_a),   # same view captured twice
        _screen(url_b, PAGE_B, 0, side_b),
    ]
    paths = []
    for n, f in enumerate(frames, start=1):
        p = out / f"shot-{n}.png"
        f.save(p)
        paths.append(p)
    return paths


@pytest.mark.skipif(not perception.vision_available(), reason="needs macOS Vision")
def test_scroll_session_is_stitched_into_clean_documents(session):
    result = perceive(session)
    print("\n" + result.render())

    assert [s.ocr_engine for s in result.shots] == ["vision"] * 5
    assert len(result.documents) == 2, [d.shot_indexes for d in result.documents]
    doc_a, doc_b = result.documents
    assert doc_a.shot_indexes == [1, 2, 3, 4]
    assert doc_a.relations == ["scroll", "duplicate", "duplicate"]  # page ends in shot 2
    assert doc_b.shot_indexes == [5]

    # Every page line appears exactly once, in reading order.
    text = doc_a.text
    positions = []
    for n in range(1, 16):
        marker = f"Paragraph {n}:"
        assert text.count(marker) == 1, (marker, text.count(marker))
        positions.append(text.index(marker))
    for n in range(1, 16):
        marker = f"Result {n}:"
        assert text.count(marker) == 1, (marker, text.count(marker))
        positions.append(text.index(marker))
    assert positions == sorted(positions)

    # Static UI is gone: menu bar, URL bar and sidebar.
    for noise in ("Bookmarks", "arxiv.org", "Contents", "Method section"):
        assert noise not in text, noise

    # Code keeps its indentation (relative to the def line).
    def indent_of(fragment):
        line = next(l for l in text.splitlines() if fragment in l)
        return len(line) - len(line.lstrip())
    base = indent_of("def rolling_cache")
    assert indent_of("sinks = tokens") - base == 4
    assert indent_of("if len(tokens)") - base == 4
    assert indent_of("return sinks") - base == 8

    # The address bar is removed from the text but kept as the label.
    assert "arxiv.org/abs/2309.17453" in doc_a.source
    assert "openreview.net" in doc_b.source

    for n in range(1, 9):
        assert f"Reviewer note {n}:" in doc_b.text


def test_relation_without_ocr_engine():
    """Pure geometry: a scroll is detected from shifted matching lines."""
    L = perception.OcrLine
    a = perception.Shot(1, Path("a"), {}, [
        L("Static toolbar entry", 0.1, 0.05, 0.4, 0.07),
        L("First body line here", 0.2, 0.30, 0.8, 0.33),
        L("Second body line here", 0.2, 0.60, 0.8, 0.63),
        L("Third body line here", 0.2, 0.90, 0.8, 0.93)])
    b = perception.Shot(2, Path("b"), {}, [
        L("Static toolbar entry", 0.1, 0.05, 0.4, 0.07),
        L("Second body line here", 0.2, 0.30, 0.8, 0.33),
        L("Third body line here", 0.2, 0.60, 0.8, 0.63),
        L("Fourth body line here", 0.2, 0.90, 0.8, 0.93)])
    rel = perception.relate(a, b)
    assert rel.kind == "scroll"
    assert abs(rel.offset + 0.30) < 1e-6
    assert rel.static_pairs == [(0, 0)]


def test_item_numbers_stay_with_their_options():
    L = perception.OcrLine
    lines = [L("5.", 0.375, 0.40, 0.385, 0.42), L("A. O Formen", 0.40, 0.40, 0.47, 0.42),
             L("B. O Strecken", 0.40, 0.43, 0.48, 0.45), L("C. O Kurven", 0.40, 0.46, 0.47, 0.48),
             L("6.", 0.375, 0.50, 0.385, 0.52), L("A. O vorkommen", 0.40, 0.50, 0.49, 0.52),
             L("B. O wozu", 0.40, 0.53, 0.46, 0.55)]
    text = perception.layout_text(lines)
    assert "side panel" not in text
    assert [l.split()[0] for l in text.splitlines() if l.strip()[0].isdigit()] == ["5.", "6."]


def test_static_narrow_column_beside_scrolling_text_is_content():
    """Single-word answer options that stay put while the text beside them
    scrolls must not be taken for a sidebar."""
    L = perception.OcrLine
    text_a = [L(f"Line {i} of the article with plenty of words", 0.02, 0.30 + i * 0.04, 0.34, 0.32 + i * 0.04)
              for i in range(12)]
    text_b = [L(f"Line {i} of the article with plenty of words", 0.02, 0.30 + (i - 3) * 0.04, 0.34, 0.32 + (i - 3) * 0.04)
              for i in range(3, 15)]
    opts = [L(f"{c}. O wort{k}", 0.40, 0.30 + k * 0.04, 0.46, 0.32 + k * 0.04)
            for k, c in enumerate("ABCDABCD")]
    a = perception.Shot(1, Path("a.png"), {}, text_a + opts)
    b = perception.Shot(2, Path("b.png"), {}, text_b + opts)
    rel = perception.relate(a, b)
    assert rel.kind == "scroll"
    chrome = {b.lines[j].text for _, j in perception._chrome_pairs(b, rel)}
    assert not any(t.endswith(tuple(f"wort{k}" for k in range(8))) for t in chrome)
