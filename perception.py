"""Perception layer: turn a series of screenshots into clean, merged documents.

Pipeline (all local, no network):
  1. OCR each shot with Apple's Vision framework (Neural Engine, accurate,
     English + Spanish), keeping every line's position. Tesseract is the
     fallback when Vision is unavailable.
  2. Compare consecutive shots line by line. Lines that reappear at the SAME
     place are static UI (menus, tab bars, sidebars). Lines that reappear
     SHIFTED by a common offset reveal a scroll, and that offset tells us
     exactly which lines are new.
  3. Chain shots that scroll into one another into documents, drop the static
     UI, stitch the new lines in reading order, and keep indentation so code
     survives OCR.

The output is plain text per document, labelled with its source (app, window
title, URL) when the capturing machine recorded it. Topic grouping and
interpretation are left to the language model, which sees these documents.
"""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# Lines whose bottom edge sits in this top band are the macOS menu bar
# (app menus, clock, status icons) on a full-screen capture.
MENU_BAR_BAND = 0.03
# Two matched lines are "in the same place" when their tops differ by less
# than this fraction of the screen height.
STATIC_TOLERANCE = 0.006
# Scroll offsets are clustered in bins of this size.
OFFSET_BIN = 0.004
# Minimum normalized length for a line to count as evidence when matching.
MIN_KEY_LEN = 6
# A pair of shots whose static matches cover this share of both shots is a
# duplicate (the screen did not change).
DUPLICATE_SHARE = 0.85
# A pair sharing this static share is the same view with some changes.
SAME_VIEW_SHARE = 0.5


@dataclass
class OcrLine:
    """One recognised line. Coordinates are normalized to 0..1 with the
    origin at the TOP-left of the screenshot."""
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float = 1.0

    @property
    def key(self) -> str:
        return normalize(self.text)

    @property
    def height(self) -> float:
        return max(1e-6, self.y1 - self.y0)

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass
class Shot:
    index: int
    path: Path
    context: Dict[str, str] = field(default_factory=dict)
    lines: List[OcrLine] = field(default_factory=list)
    ocr_engine: str = ""
    chrome: set = field(default_factory=set)  # indexes into lines
    url_guess: str = ""  # address-bar text read from the screen, for labels only
    size: Tuple[int, int] = (0, 0)  # pixels; positions only compare within one size

    @property
    def source(self) -> str:
        for k in ("url", "window", "app"):
            v = (self.context.get(k) or "").strip()
            if v:
                return v
        return ""

    def content(self) -> List[OcrLine]:
        return [ln for i, ln in enumerate(self.lines) if i not in self.chrome]


@dataclass
class Relation:
    """How shot B relates to the shot before it (A)."""
    kind: str            # "scroll" | "duplicate" | "same-view" | "new-view"
    offset: float = 0.0  # B.y - A.y for scrolled content (negative = scrolled down)
    static_pairs: List[Tuple[int, int]] = field(default_factory=list)
    support: int = 0
    moved: List[int] = field(default_factory=list)  # B lines that moved with the scroll


@dataclass
class Document:
    id: str
    source: str
    shot_indexes: List[int]
    relations: List[str]
    text: str


@dataclass
class Perception:
    shots: List[Shot]
    documents: List[Document]

    def render(self) -> str:
        """Plain-text rendering for the language model."""
        parts = []
        for d in self.documents:
            shots = ", ".join(str(i) for i in d.shot_indexes)
            how = " → ".join(d.relations) if d.relations else "single shot"
            parts.append(f"=== {d.id} | source: {d.source or 'unknown'} | "
                         f"shots {shots} | {how} ===")
            parts.append(d.text.strip() or "(no text recognised)")
            parts.append("")
        return "\n".join(parts).strip()

    def shot_text(self, shot_index: int) -> str:
        lanes = getattr(self, "_lanes", {}).get(shot_index)
        if lanes is None:
            shot = next((s for s in self.shots if s.index == shot_index), None)
            return layout_text(shot.content()) if shot else ""
        if len(lanes) == 1:
            return layout_text(lanes[0][0], left=lanes[0][1])
        return "\n\n".join(f"[column {k} of {len(lanes)}]\n{layout_text(lines, left=left)}"
                            for k, (lines, left) in enumerate(lanes, start=1))


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------
def normalize(text: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in text).split())


def vision_available() -> bool:
    try:
        import Vision  # noqa: F401
        return True
    except Exception:
        return False


VISION_LANGUAGES = ("en-US", "es-ES", "fr-FR", "pt-BR", "de-DE", "it-IT")


def vision_ocr(path: Path, languages: Sequence[str] = VISION_LANGUAGES) -> List[OcrLine]:
    import objc
    with objc.autorelease_pool():
        return _vision_ocr(path, languages)


def _vision_ocr(path: Path, languages: Sequence[str]) -> List[OcrLine]:
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(str(path))
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    try:
        supported, _ = request.supportedRecognitionLanguagesAndReturnError_(None)
        supported = set(supported or [])
    except Exception:
        supported = set()
    request.setRecognitionLanguages_([l for l in languages if not supported or l in supported]
                                     or ["en-US"])
    if hasattr(request, "setAutomaticallyDetectsLanguage_"):
        request.setAutomaticallyDetectsLanguage_(True)
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError(f"Vision OCR failed: {error}")
    lines: List[OcrLine] = []
    for obs in request.results() or []:
        candidates = obs.topCandidates_(1)
        if not candidates:
            continue
        cand = candidates[0]
        box = obs.boundingBox()  # normalized, origin bottom-left
        x0, w = float(box.origin.x), float(box.size.width)
        h = float(box.size.height)
        top = 1.0 - (float(box.origin.y) + h)
        text = str(cand.string()).strip()
        if text:
            lines.append(OcrLine(text, x0, top, x0 + w, top + h, float(cand.confidence())))
    return lines


def tesseract_ocr(path: Path) -> List[OcrLine]:
    import pytesseract
    from PIL import Image

    with Image.open(path) as im:
        width, height = im.size
        data = pytesseract.image_to_data(im, output_type=pytesseract.Output.DICT)
    groups: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
    for i, word in enumerate(data["text"]):
        if word.strip():
            groups[(data["block_num"][i], data["par_num"][i], data["line_num"][i])].append(i)
    lines: List[OcrLine] = []
    for idxs in groups.values():
        words = [data["text"][i] for i in idxs]
        x0 = min(data["left"][i] for i in idxs) / width
        y0 = min(data["top"][i] for i in idxs) / height
        x1 = max(data["left"][i] + data["width"][i] for i in idxs) / width
        y1 = max(data["top"][i] + data["height"][i] for i in idxs) / height
        confs = [float(data["conf"][i]) for i in idxs if float(data["conf"][i]) >= 0]
        lines.append(OcrLine(" ".join(words), x0, y0, x1, y1,
                             (sum(confs) / len(confs) / 100) if confs else 0.5))
    return lines


def ocr_lines(path: Path) -> Tuple[List[OcrLine], str]:
    """Vision first, Tesseract as fallback. Returns (lines, engine)."""
    if vision_available():
        try:
            lines = vision_ocr(path)
            if lines:
                return lines, "vision"
        except Exception:
            pass
    return tesseract_ocr(path), "tesseract"


# ---------------------------------------------------------------------------
# Layout → text
# ---------------------------------------------------------------------------
def _rows(lines: List[OcrLine]) -> List[List[OcrLine]]:
    """Group lines that sit on the same visual row (overlapping vertically)."""
    rows: List[List[OcrLine]] = []
    for ln in sorted(lines, key=lambda l: (l.yc, l.x0)):
        if rows:
            last = rows[-1]
            ref = statistics.median(l.yc for l in last)
            tol = 0.5 * statistics.median(l.height for l in last)
            if abs(ln.yc - ref) <= tol:
                last.append(ln)
                continue
        rows.append([ln])
    return [sorted(r, key=lambda l: l.x0) for r in rows]


def lines_to_text(lines: List[OcrLine], keep_indent: bool = True,
                  left: Optional[float] = None) -> str:
    """Reading-order text. Indentation is reconstructed from each row's left
    edge (relative to `left`, default the leftmost row), so indented code
    keeps its structure."""
    if not lines:
        return ""
    char_widths = [_char_w(l) for l in lines if len(l.text.strip()) >= 4]
    block_w = statistics.median(char_widths) if char_widths else 0.006
    rows = _rows(lines)
    if left is None:
        left = min(r[0].x0 for r in rows)
    out = []
    for r in rows:
        indent = ""
        if keep_indent:
            # Measure the indent in the row's own character width: code is
            # monospaced and often in a different font than the prose.
            first = r[0]
            w = _char_w(first) if len(first.text.strip()) >= 4 else block_w
            n = int(round((first.x0 - left) / w)) if w > 0 else 0
            indent = " " * max(0, min(n, 40))
        out.append(indent + "   ".join(l.text for l in r))
    return "\n".join(out)


_ITEM_LABEL = re.compile(r"^(\d{1,3}|[ivxlIVXL]{1,5}|[a-zA-Z])\s?[.):]?$")


def layout_text(lines: List[OcrLine], left: Optional[float] = None) -> str:
    """Like lines_to_text, but a side panel (lines lying entirely left of the
    main column) is moved out of the reading flow into one trailing line, so
    a sidebar does not interleave with the text it sits next to."""
    if len(lines) < 3:
        return lines_to_text(lines, left=left)
    bins = Counter(round(l.x0, 2) for l in lines)
    main_left = max(bins.items(), key=lambda kv: (kv[1], -kv[0]))[0] - 0.005
    side = [l for l in lines if l.x1 < main_left - 0.005]
    # Item numbers ("5.", "12", "iv)") level with a line of the main column
    # label that line: they stay in the reading flow.
    labels = [l for l in side if _ITEM_LABEL.match(l.text.strip()) and any(
        abs(m.yc - l.yc) < 0.6 * max(m.y1 - m.y0, l.y1 - l.y0)
        for m in lines if m not in side)]
    side = [l for l in side if l not in labels]
    main = [l for l in lines if l not in side]
    if len(side) < 2 or len(main) < 2:
        return lines_to_text(lines, left=left)
    text = lines_to_text(main, left=min(l.x0 for l in main))
    panel = " · ".join(l.text for l in sorted(side, key=lambda l: (l.y0, l.x0)))
    return f"{text}\n[side panel: {panel}]"


def _char_w(line: OcrLine) -> float:
    return (line.x1 - line.x0) / max(1, len(line.text))


_URL_RE = re.compile(r"\b((?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?)", re.I)


def page_key(shot: "Shot") -> str:
    """Identity of the page a shot shows: recorded source, else the address
    bar read from the screen (normalised, without the browser's decorations)."""
    if shot.source:
        return shot.source.split("://", 1)[-1].rstrip("/")
    m = _URL_RE.search(shot.url_guess or "")
    return m.group(1).split("://", 1)[-1].rstrip("/").lower() if m else ""


def _url_guess(lines: List[OcrLine]) -> str:
    """The address-bar text, if one is visible near the top of the screen."""
    for l in sorted(lines, key=lambda l: l.y0):
        if l.y0 > 0.15:
            break
        m = _URL_RE.search(l.text)
        if m and "." in m.group(1) and not m.group(1)[0].isdigit():
            return l.text.strip()
    return ""


# ---------------------------------------------------------------------------
# Comparing consecutive shots
# ---------------------------------------------------------------------------
def relate(a: Shot, b: Shot) -> Relation:
    a_by_key: Dict[str, List[int]] = defaultdict(list)
    for i, ln in enumerate(a.lines):
        if len(ln.key) >= MIN_KEY_LEN:
            a_by_key[ln.key].append(i)

    static_pairs: List[Tuple[int, int]] = []
    shifted: List[Tuple[int, int, float]] = []
    for j, ln in enumerate(b.lines):
        if len(ln.key) < MIN_KEY_LEN:
            continue
        for i in a_by_key.get(ln.key, []):
            dy = ln.y0 - a.lines[i].y0
            if abs(dy) < STATIC_TOLERANCE:
                static_pairs.append((i, j))
            else:
                shifted.append((i, j, dy))

    a_keyed = sum(1 for l in a.lines if len(l.key) >= MIN_KEY_LEN) or 1
    b_keyed = sum(1 for l in b.lines if len(l.key) >= MIN_KEY_LEN) or 1
    static_share = min(len({i for i, _ in static_pairs}) / a_keyed,
                       len({j for _, j in static_pairs}) / b_keyed)

    if shifted:
        bins = Counter(round(dy / OFFSET_BIN) for _, _, dy in shifted)
        best_bin, support = bins.most_common(1)[0]
        # Neighbouring bins belong to the same offset (OCR boxes jitter).
        support += bins.get(best_bin - 1, 0) + bins.get(best_bin + 1, 0)
        if support >= 2 and support >= 0.3 * len(shifted):
            moved = [(j, dy) for _, j, dy in shifted if abs(round(dy / OFFSET_BIN) - best_bin) <= 1]
            return Relation("scroll", statistics.median(dy for _, dy in moved), static_pairs,
                            support, sorted({j for j, _ in moved}))

    if static_share >= DUPLICATE_SHARE:
        return Relation("duplicate", 0.0, static_pairs, len(static_pairs))
    if static_share >= SAME_VIEW_SHARE:
        return Relation("same-view", 0.0, static_pairs, len(static_pairs))
    return Relation("new-view", 0.0, static_pairs, len(static_pairs))


# ---------------------------------------------------------------------------
# Columns ("lanes")
# ---------------------------------------------------------------------------
MIN_COLUMN_LINES = 4
MIN_COLUMN_WIDTH = 0.2
EDGE_STRIP = 0.18          # sidebars live within this share of either screen edge


def split_columns(lines: List[OcrLine], idx: List[int]) -> List[List[int]]:
    """Split a shot's lines into side-by-side columns (left to right) at the
    vertical gutter that the fewest lines cross. Narrow strips (sidebars) are
    not columns; they are handled as UI or side panels."""
    if len(idx) < 2 * MIN_COLUMN_LINES:
        return [idx]
    # Columns are measured on all lines (an answer column may hold only short
    # words), but the gutter is judged by the body text (25+ characters) that
    # crosses it: short labels, tab titles and icons are scattered and would
    # hide it.
    all_idx = idx
    body = [i for i in idx if len(lines[i].text) >= 25]
    judge = body if len(body) >= 2 * MIN_COLUMN_LINES else idx
    best = None
    for step in range(30, 171):                      # x = 0.15 .. 0.85
        x = step * 0.005
        left = [i for i in idx if lines[i].x1 <= x]
        right = [i for i in idx if lines[i].x0 >= x]
        if len(left) < MIN_COLUMN_LINES or len(right) < MIN_COLUMN_LINES:
            continue
        lw = max(lines[i].x1 for i in left) - min(lines[i].x0 for i in left)
        rw = max(lines[i].x1 for i in right) - min(lines[i].x0 for i in right)
        if lw < MIN_COLUMN_WIDTH or rw < MIN_COLUMN_WIDTH:
            continue
        # Columns sit side by side: their vertical extents must overlap.
        lt, lb = min(lines[i].y0 for i in left), max(lines[i].y1 for i in left)
        rt, rb = min(lines[i].y0 for i in right), max(lines[i].y1 for i in right)
        if min(lb, rb) - max(lt, rt) < 0.5 * min(lb - lt, rb - rt):
            continue
        cross = sum(1 for i in judge if lines[i].x0 < x < lines[i].x1)
        score = (cross, -min(len(left), len(right)))
        if best is None or score < best[0]:
            best = (score, x)
    if best is None or best[0][0] > 0.1 * len(judge):
        return [all_idx]
    x = best[1]
    left = [i for i in all_idx if (lines[i].x0 + lines[i].x1) / 2 < x]
    right = [i for i in all_idx if (lines[i].x0 + lines[i].x1) / 2 >= x]
    return split_columns(lines, left) + split_columns(lines, right)


def _chrome_pairs(b: Shot, rel: Relation) -> List[Tuple[int, int]]:
    """Which lines that stayed put during a scroll are UI chrome.

    Static lines in the same vertical strip as the scrolling content are
    chrome (headers, address bar, toolbars above or below it). Static lines
    beside it are chrome only if they form a narrow strip (a sidebar); a wide
    panel that simply did not scroll (text left, questions right) is content.
    """
    if not rel.moved:
        return rel.static_pairs
    moved = [b.lines[j] for j in rel.moved]
    x0, x1 = min(l.x0 for l in moved), max(l.x1 for l in moved)
    in_band = [(i, j) for i, j in rel.static_pairs
               if b.lines[j].x1 > x0 and b.lines[j].x0 < x1]
    beside = [(i, j) for i, j in rel.static_pairs if (i, j) not in in_band]
    # Beside it, only a strip at the screen edge is a sidebar. A column in
    # between that did not scroll is content, however narrow (answer options
    # can be single words).
    edge = [(i, j) for i, j in beside
            if b.lines[j].x1 <= EDGE_STRIP or b.lines[j].x0 >= 1 - EDGE_STRIP]
    return in_band + edge


def _sub_shot(shot: Shot, idx: List[int]) -> Tuple[Shot, List[int]]:
    sub = Shot(shot.index, shot.path, shot.context, [shot.lines[i] for i in idx],
               shot.ocr_engine)
    sub.chrome = {k for k, i in enumerate(idx) if i in shot.chrome}
    return sub, idx


def _reading_order(lines: List[OcrLine], idx: List[int]) -> List[int]:
    rows = _rows([lines[i] for i in idx])
    pos = {id(lines[i]): i for i in idx}
    return [pos[id(l)] for r in rows for l in r]


def _distinct(key: str) -> bool:
    return len(key) >= MIN_KEY_LEN


FUZZY_RATIO = 0.8


def _canonical(d_keys: Sequence[str], b_keys: Sequence[str]) -> List[str]:
    """Map each key of B to an equal or near-equal key of D (OCR reads the
    same line slightly differently from shot to shot, above all a line cut
    by the panel edge)."""
    import difflib
    d_set = set(d_keys)
    d_long = [k for k in d_set if _distinct(k)]
    out = []
    for k in b_keys:
        if k in d_set or not _distinct(k):
            out.append(k)
            continue
        best, best_r = k, FUZZY_RATIO
        for c in d_long:
            if abs(len(c) - len(k)) > 0.4 * max(len(c), len(k)):
                continue
            sm = difflib.SequenceMatcher(None, c, k, autojunk=False)
            if sm.real_quick_ratio() < best_r or sm.quick_ratio() < best_r:
                continue
            r = sm.ratio()
            if r >= best_r:
                best, best_r = c, r
        out.append(best)
    return out


def _key_overlap(a_keys: Sequence[str], b_keys: Sequence[str]) -> int:
    canon = _canonical(a_keys, b_keys)
    return len({k for k in a_keys if _distinct(k)} & {k for k in canon if _distinct(k)})


# ---------------------------------------------------------------------------
# Stitching by text sequence
# ---------------------------------------------------------------------------
@dataclass
class _Entry:
    line: OcrLine
    shot: int
    left: Optional[float]


def _merge_lane(entries: List[_Entry], new: List[OcrLine], shot: int,
                left: Optional[float]) -> Optional[int]:
    """Merge one column of a new shot into a document column by aligning the
    text sequences (works across crops, window sizes and independent panel
    scrolling). Returns how many lines were added, or None if the column has
    no overlap with the document column at all."""
    import difflib
    d_keys = [e.line.key for e in entries]
    b_keys = _canonical(d_keys, [l.key for l in new])
    sm = difflib.SequenceMatcher(None, d_keys, b_keys, autojunk=False)
    # A block counts if it holds 2+ distinctive lines, or one long one (a
    # full line of prose is unique enough on its own).
    blocks = [b for b in sm.get_matching_blocks() if b.size >= 1 and (
        sum(_distinct(k) for k in d_keys[b.a:b.a + b.size]) >= 2
        or any(len(k) >= 40 for k in d_keys[b.a:b.a + b.size]))]
    if not blocks:
        return None
    added = 0
    last = max(blocks, key=lambda b: b.b + b.size)      # last overlap, in B's order
    tail = new[last.b + last.size:]
    if last.a + last.size >= len(entries) - 2:          # scrolled down: extend
        entries.extend(_Entry(l, shot, left) for l in tail)
        added += len(tail)
    else:
        # The overlap is earlier in the document (e.g. a header both shots
        # share) but this shot ends with lines the document lacks: keep them.
        d_set = set(d_keys)
        unseen = [k for k in b_keys[last.b + last.size:] if _distinct(k) and k not in d_set]
        if len(unseen) >= 2:
            entries.append(_marker_entry("[…]", shot))
            entries.extend(_Entry(l, shot, left) for l in tail)
            added += len(tail)
    first = min(blocks, key=lambda b: b.a)
    if first.a <= 1 and first.b > 0:                    # scrolled up: prepend
        head = new[:first.b]
        entries[0:0] = [_Entry(l, shot, left) for l in head]
        added += len(head)
    return added


def _lane_x(entries: List[_Entry]) -> float:
    """Horizontal centre of a column, from its substantial lines only (stray
    tab titles, icons and labels would pull it around)."""
    lines = [e.line for e in entries if e.left != 0.0]
    body = [l for l in lines if len(l.text) >= 25] or lines
    xs = [(l.x0 + l.x1) / 2 for l in body]
    return statistics.median(xs) if xs else 0.0


def _render_entries(entries: List[_Entry]) -> str:
    out, run = [], []

    def flush():
        if run:
            out.append(layout_text([e.line for e in run], left=run[0].left))

    for e in entries:
        if run and (e.shot != run[0].shot or e.left != run[0].left):
            flush()
            run = []
        run.append(e)
    flush()
    return "\n".join(t for t in out if t.strip())


def _uncovered(doc: dict, lanes: List[List[_Entry]], shots: List[Shot]) -> str:
    """Safety net: substantial lines of the document's shots that the
    stitching did not place. Merging may get the order wrong; it must never
    lose text."""
    placed = [e.line.key for es in lanes for e in es]
    placed_set = set(placed)
    parts = []
    for shot in shots:
        if shot.index not in doc["shots"]:
            continue
        content = [l for l in shot.content() if len(l.key) >= 3]
        canon = _canonical(placed, [l.key for l in content])
        missing = [l for l, k in zip(content, canon) if k not in placed_set]
        if missing:
            parts.append(f"[not merged, from shot {shot.index}]\n" + layout_text(missing))
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


def _marker_entry(text: str, shot: int) -> _Entry:
    return _Entry(OcrLine(text, 0, 0, 1, 0.01), shot, 0.0)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def perceive(paths: Sequence[Path],
             contexts: Optional[Sequence[Dict[str, str]]] = None,
             ocr=ocr_lines) -> Perception:
    from concurrent.futures import ThreadPoolExecutor

    contexts = list(contexts or [{} for _ in paths])
    with ThreadPoolExecutor(max_workers=4) as pool:
        ocr_results = list(pool.map(lambda p: ocr(Path(p)), paths))
    shots: List[Shot] = []
    for n, (p, ctx, (lines, engine)) in enumerate(zip(paths, contexts, ocr_results), start=1):
        shot = Shot(n, Path(p), dict(ctx or {}), lines, engine)
        shot.chrome |= {i for i, l in enumerate(lines) if l.y1 <= MENU_BAR_BAND}
        shot.url_guess = _url_guess(lines)
        try:
            from PIL import Image
            with Image.open(p) as im:
                shot.size = im.size
        except Exception:
            pass
        shots.append(shot)

    def lanes_of(shot: Shot) -> List[List[int]]:
        idx = [i for i in range(len(shot.lines)) if i not in shot.chrome]
        return split_columns(shot.lines, idx)

    # Pass 1 (geometry): within each pair of matching columns of consecutive
    # shots, lines that stay put while the column scrolls are UI chrome.
    for a, b in zip(shots, shots[1:]):
        if abs(a.size[0] - b.size[0]) > 2 or abs(a.size[1] - b.size[1]) > 2:
            continue   # different frames (resized window, different crop)
        b_lanes = lanes_of(b)
        for a_idx in lanes_of(a):
            a_keys = [a.lines[i].key for i in a_idx]
            match = max(b_lanes, default=None,
                        key=lambda bi: _key_overlap(a_keys, [b.lines[i].key for i in bi]))
            if match is None:
                continue
            sa, ia = _sub_shot(a, a_idx)
            sb, ib = _sub_shot(b, match)
            rel = relate(sa, sb)
            if rel.kind == "scroll":
                pairs = _chrome_pairs(sb, rel)
                a.chrome |= {ia[i] for i, _ in pairs}
                b.chrome |= {ib[j] for _, j in pairs}
    chrome_keys = {s.lines[i].key for s in shots for i in s.chrome if _distinct(s.lines[i].key)}
    # Window captures of different sizes defeat the position test: text that
    # recurs in 3+ shots and always sits in the top strip is browser/app UI.
    seen_at: Dict[str, List[float]] = defaultdict(list)
    for s in shots:
        for l in {l.key: l for l in s.lines if _distinct(l.key)}.values():
            seen_at[l.key].append(l.y0)
    chrome_keys |= {k for k, ys in seen_at.items() if len(ys) >= 3 and max(ys) < 0.15}
    for s in shots:
        s.chrome |= {i for i, l in enumerate(s.lines) if l.key in chrome_keys}

    # Pass 2 (text): stitch each column of each shot into the open document.
    documents: List[dict] = []
    current: Optional[dict] = None

    def shot_lanes(shot: Shot) -> List[Tuple[List[OcrLine], Optional[float]]]:
        result = []
        for idx in lanes_of(shot):
            if not idx:
                continue
            ordered = _reading_order(shot.lines, idx)
            lines = [shot.lines[i] for i in ordered]
            result.append((lines, min(l.x0 for l in lines)))
        return result

    def new_doc(shot: Shot, lanes) -> dict:
        return {"source": shot.source, "page": page_key(shot), "shots": [shot.index], "relations": [],
                "lanes": [[_Entry(l, shot.index, left) for l in lines] for lines, left in lanes]}

    for shot in shots:
        lanes = shot_lanes(shot)
        if current is not None:
            pk = page_key(shot)
            same_page = bool(pk) and pk == current["page"]
            conflict = bool(pk) and bool(current["page"]) and pk != current["page"]
            doc_lanes = sorted(current["lanes"], key=_lane_x)
            if len(lanes) == len(doc_lanes):
                # Same layout: pair columns by order, left to right. Positions
                # are not comparable across windows of different sizes.
                pairs = list(zip(lanes, doc_lanes))
            else:
                pairs = []
                for lines, left in lanes:
                    keys = [l.key for l in lines]
                    best = max(doc_lanes, key=lambda es: _key_overlap([e.line.key for e in es], keys))
                    pairs.append(((lines, left), best if _key_overlap(
                        [e.line.key for e in best], keys) else None))
            overlaps = [p for p in pairs if p[1] is not None and _key_overlap(
                [e.line.key for e in p[1]], [l.key for l in p[0][0]])]
            if not conflict and (overlaps or same_page):
                added_total = 0
                for (lines, left), target in pairs:
                    if target is None:
                        current["lanes"].append([_Entry(l, shot.index, left) for l in lines])
                        added_total += len(lines)
                        continue
                    added = _merge_lane(target, lines, shot.index, left)
                    if added is None:   # no overlap: the panel moved on by a screen or more
                        target.append(_marker_entry("[…]", shot.index))
                        target.extend(_Entry(l, shot.index, left) for l in lines)
                        added = len(lines)
                    added_total += added
                current["shots"].append(shot.index)
                current["relations"].append("scroll" if added_total else "duplicate")
                current["source"] = current["source"] or shot.source
                current["page"] = current["page"] or pk
                continue
        # No overlap with the open document: same source as an earlier one?
        target = None
        pk = page_key(shot)
        if pk:
            pool_docs = documents + ([current] if current else [])
            target = next((d for d in reversed(pool_docs) if d["page"] == pk), None)
        if current is not None and current is not target:
            documents.append(current)
        if target is not None:
            if target in documents:
                documents.remove(target)
            for lines, left in lanes:
                keys = [l.key for l in lines]
                # Merge where the text overlaps; otherwise continue the column
                # at the same horizontal position, after a gap marker.
                overlaps = [(es, _key_overlap([e.line.key for e in es], keys)) for es in target["lanes"]]
                best = max(overlaps, key=lambda t: t[1], default=(None, 0))
                if best[1] and _merge_lane(best[0], lines, shot.index, left) is not None:
                    continue
                xc = statistics.median((l.x0 + l.x1) / 2 for l in lines)
                es = min(target["lanes"], default=None,
                         key=lambda es: abs(_lane_x(es) - xc))
                if es is None or abs(_lane_x(es) - xc) > 0.15:
                    target["lanes"].append([_Entry(l, shot.index, left) for l in lines])
                else:
                    es.append(_marker_entry("[… gap: not captured …]", shot.index))
                    es.extend(_Entry(l, shot.index, left) for l in lines)
            target["shots"].append(shot.index)
            target["relations"].append("gap")
            current = target
        else:
            current = new_doc(shot, lanes)
    if current is not None:
        documents.append(current)

    docs: List[Document] = []
    for n, d in enumerate(documents, start=1):
        lanes = [es for es in d["lanes"] if es]
        # Pieces of the same panel that never overlapped sit at about the same
        # horizontal position: join them in capture order.
        lanes.sort(key=lambda es: min(e.shot for e in es))
        joined: List[List[_Entry]] = []
        for es in lanes:
            near = next((j for j in joined if abs(_lane_x(j) - _lane_x(es)) <= 0.15), None)
            if near is None:
                joined.append(list(es))
            else:
                near.append(_marker_entry("[…]", es[0].shot))
                near.extend(es)
        lanes = sorted(joined, key=_lane_x)
        if len(lanes) == 1:
            text = _render_entries(lanes[0])
        else:
            text = "\n\n".join(f"[column {k} of {len(lanes)}]\n{_render_entries(es)}"
                               for k, es in enumerate(lanes, start=1))
        text += _uncovered(d, lanes, shots)
        label = d["source"] or next(
            (s.url_guess for s in shots if s.index in d["shots"] and s.url_guess), "")
        docs.append(Document(f"D{n}", label, d["shots"], d["relations"], text))
    perception = Perception(shots, docs)
    perception._lanes = {s.index: shot_lanes(s) for s in shots}
    return perception
