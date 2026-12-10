"""The answer bubble: a small floating panel with the answers.

Started by the Mini agent on fn+F3 (python bubble.py data/last_answer.json)
or from the menu bar icon; started again it closes (one bubble at a time).
It opens on the newest answer; ‹ › (or the ← → keys) step through earlier
ones, kept in data/answers/. Esc or ✕ closes it. It does not open while the
screen is being shared (see menubar.held), and closes if sharing starts.

It does not take focus away from the app you are in (a non-activating
panel), has no Dock icon, and makes no sound. Text can be scrolled, selected
and copied; code is shown in a monospaced font.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import objc
from AppKit import (NSApp, NSApplication, NSBackingStoreBuffered, NSButton, NSColor,
                    NSFont, NSMakeRect, NSMutableAttributedString, NSMutableParagraphStyle, NSPanel, NSTextTab,
                    NSScreen, NSScrollView, NSTextField, NSTextView, NSVisualEffectView)
from Foundation import NSAttributedString, NSObject

WIDTH = 440
MARGIN = 12
PAD = 10
HEIGHT_SHARE = 0.25   # at most a quarter of the screen; the rest scrolls
ALPHA = 0.80
BORDERLESS, NONACTIVATING = 0, 1 << 7
FLOATING_LEVEL = 3
ACCESSORY = 1
FONT_SIZE = 11.5
TITLE_H = 18
KEY_DOWN, LEFT, RIGHT = 10, 123, 124
PIN_TOP, GROW_H = 8, 16     # NSAutoresizingMask bits
ROOT = Path(__file__).resolve().parent
PIDFILE = ROOT / "data" / "bubble.pid"     # same file as menubar.PIDFILE


def load_answers(last_answer: Path) -> list:
    """Oldest first; the newest is last. Falls back to the last answer alone."""
    answers = []
    folder = last_answer.parent / "answers"
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            answers.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            pass
    if not answers and last_answer.exists():
        answers.append(json.loads(last_answer.read_text()))
    return answers


def heading(answer: dict, i: int, n: int) -> str:
    when = answer.get("at") or ""
    day = answer.get("date")
    if day and day != datetime.now().strftime("%Y-%m-%d"):
        try:
            when = datetime.strptime(day, "%Y-%m-%d").strftime("%b %-d ") + when
        except ValueError:
            pass
    head = " · ".join(x for x in (f"{i + 1}/{n}" if n > 1 else "", when.strip(),
                                  answer.get("title")) if x)
    if answer.get("telegram_error"):
        head += "  (not on Telegram)"
    return head or "Last answer"


# ---------------------------------------------------------------------------
# Reading the answer: the plain text the Studio sends (see ultra.answer_text)
# has a steady shape; each line gets a kind, and each kind a look.
_STATUS = re.compile(r"^[✓✗·]\s")
_SEPARATOR = re.compile(r"^[━─=_-]{6,}$")
_CAPTION = re.compile(r"^(Problem #\d+|solution (passed|passes|failed)|.*answered via |"
                      r"Full solution attached|No (code|answer) )", re.I)
_HEADING = re.compile(r"^\d{1,2}\.\s+\S.{0,110}$")
_UNSURE = re.compile(r"^(Unsure|Change)\b", re.I)
_FILENAME = re.compile(r"^[\w.-]+\.(py|js|ts|java|cpp|c|go|rb|rs|sql|txt|md)$")


def parse(text: str, title: str = "") -> list:
    """[(kind, line)]: the watch summary first ("status", "hero", "unsure"),
    then headings, captions, Q/A, bullets, code, sources and caveats."""
    out, lines = [], text.splitlines()
    i = 0
    # the watch summary: up to the first blank line or ━━━ separator
    while i < len(lines) and lines[i].strip() and not _SEPARATOR.match(lines[i].strip()):
        line = lines[i].strip()
        if _STATUS.match(line):
            out.append(("status", line))
        elif _UNSURE.match(line):
            out.append(("unsure", line))
        elif not (len(line) > 90 and line.endswith("…")):   # cut; the full text follows
            out.append(("hero", line))
        i += 1
    out.append(("gap", ""))                    # the summary stands apart
    in_code = in_answer = in_caveats = False
    for raw in lines[i:]:
        line = raw.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            out.append(("comment" if line.startswith(("#", "//")) else "code", raw.rstrip()))
            continue
        if not line:
            in_answer = False
            out.append(("gap", ""))
            continue
        if _SEPARATOR.match(line) or (title and line == title.strip()):
            continue
        if line.startswith("Q:"):
            in_answer = False
            out.append(("question", line[2:].strip()))
        elif line.startswith("A:"):
            in_answer = True
            out.append(("answer", line[2:].strip()))
        elif in_answer and raw[:1].isspace():
            out.append(("code", raw.rstrip()))
        elif line.startswith("Answer:"):
            out.append(("verdict", line[7:].strip()))
        elif line.rstrip(":").lower() in ("caveats", "watch out", "notes"):
            in_caveats = True
            out.append(("caveat_head", line.rstrip(":")))
        elif line.startswith(("•", "- ", "* ")):
            out.append(("caveat" if in_caveats else "bullet", line.lstrip("•-* ").strip()))
        elif line.startswith("Sources:"):
            out.append(("source", line))
        elif _CAPTION.match(line):
            out.append(("caption", line))
        elif _FILENAME.match(line):
            out.append(("file", line))
        elif _HEADING.match(line) and not in_answer:
            out.append(("heading", line))
        else:
            out.append(("answer_more" if in_answer else "body", line))
    # no runs of blank lines, none at the ends, none between captions
    tidy = []
    for kind, line in out:
        if kind == "gap" and (not tidy or tidy[-1][0] == "gap"):
            continue
        if kind == "caption" and len(tidy) > 1 and tidy[-1][0] == "gap" and tidy[-2][0] == "caption":
            tidy.pop()
        tidy.append((kind, line))
    while tidy and tidy[-1][0] == "gap":
        tidy.pop()
    # captions ("Problem #3 · programming", "solution passed…") stay together
    return [t for k, t in enumerate(tidy)
            if not (t[0] == "gap" and 0 < k < len(tidy) - 1
                    and tidy[k - 1][0] == "caption" and tidy[k + 1][0] in ("caption", "file"))]


_TAG = re.compile(r"\s(\[(?:both|text|image|ocr|model)\]|\((?:low|medium|high) confidence\))\s*$", re.I)
_OPTION = re.compile(r"^([A-H](?:\)|\b))(\s*[–—-]\s+|\s*$)")
_TICK = re.compile(r"`([^`]+)`")


def styled(text: str, title: str = "") -> NSMutableAttributedString:
    """The answer, laid out: summary on top, then the explanation."""
    size = FONT_SIZE
    sys_font = NSFont.systemFontOfSize_
    bold = lambda pt: NSFont.systemFontOfSize_weight_(pt, 0.4)   # semibold
    mono = NSFont.monospacedSystemFontOfSize_weight_(size - 1, 0.0)
    c = {"text": NSColor.labelColor(), "dim": NSColor.secondaryLabelColor(),
         "faint": NSColor.tertiaryLabelColor(), "green": NSColor.systemGreenColor(),
         "red": NSColor.systemRedColor(), "orange": NSColor.systemOrangeColor(),
         "blue": NSColor.systemBlueColor(), "teal": NSColor.systemTealColor(),
         "purple": NSColor.systemPurpleColor()}

    def para(before=0.0, indent=0.0, head=None, after=0.0, line=1.0, tab=None):
        p = NSMutableParagraphStyle.alloc().init()
        if tab is not None:                     # bullet text and its wrapped lines line up
            p.setTabStops_([NSTextTab.alloc().initWithTextAlignment_location_options_(0, tab, {})])
        p.setParagraphSpacingBefore_(before)
        p.setParagraphSpacing_(after)
        p.setFirstLineHeadIndent_(indent if head is None else head)
        p.setHeadIndent_(indent)
        p.setLineHeightMultiple_(line)
        return p

    out = NSMutableAttributedString.alloc().init()

    def add(s, font, color, p):
        out.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
            s, {"NSFont": font, "NSColor": color, "NSParagraphStyle": p}))

    def rich(s, font, color, p):
        """Inline `code` in monospace; trailing [both] / (medium confidence) faint."""
        tag = _TAG.search(s)
        if tag:
            s = s[:tag.start()]
        parts = _TICK.split(s)
        for k, part in enumerate(parts):
            if part:
                add(part, mono if k % 2 else font, color, p)
        if tag:
            add("  " + tag.group(1), sys_font(size - 2), c["faint"], p)

    first = True
    for kind, line in parse(text, title):
        nl = "" if first else "\n"
        first = False
        if kind == "gap":                       # a small blank line between sections
            if nl:
                add("\n\n", sys_font(5), c["text"], para())
            first = True
            continue
        if kind == "status":
            color = (c["green"] if line.startswith("✓") else
                     c["red"] if line.startswith("✗") else c["orange"])
            add(nl + line.upper().replace(" · ", "  ·  "), bold(size - 2), color,
                para(after=3))
        elif kind == "hero":
            rich(nl + line, bold(size + 1.5), c["text"], para(after=2, line=1.05))
        elif kind == "unsure":
            add(nl + line, bold(size - 0.5), c["orange"], para(before=2))
        elif kind == "heading":
            num, _, rest = line.partition(" ")
            add(nl + num + " ", bold(size + 0.5), c["blue"], para(before=6, after=2))
            rich(rest, bold(size + 0.5), c["text"], para(before=6, after=2))
        elif kind == "caption":
            add(nl + line, sys_font(size - 1.5), c["dim"], para(after=1))
        elif kind == "verdict":
            add(nl + "Answer  ", bold(size - 1), c["green"], para(before=4, after=4))
            rich(line, bold(size + 2), c["text"], para(before=4, after=4))
        elif kind == "question":
            add(nl + "Q  ", bold(size - 1), c["blue"], para(before=7, indent=18, head=0))
            rich(line, bold(size), c["text"], para(before=7, indent=18, head=0))
        elif kind == "answer":
            p = para(before=2, indent=18, head=0, line=1.05)
            add(nl + "→  ", bold(size - 1), c["green"], p)
            m = _OPTION.match(line)
            if m:                                   # "B – the option text": the letter stands out
                add(m.group(1), bold(size + 1), c["green"], p)
                add(m.group(2), sys_font(size), c["dim"], p)
                line = line[m.end():]
            rich(line, sys_font(size), c["text"], p)
        elif kind == "answer_more":
            rich(nl + line, sys_font(size), c["text"], para(indent=18, line=1.05))
        elif kind in ("bullet", "caveat"):
            color = c["orange"] if kind == "caveat" else c["dim"]
            p = para(before=1.5, indent=16, head=4, line=1.05, tab=16)
            add(nl + "•\t", bold(size), color, p)
            rich(line, sys_font(size - 0.5), c["text"], p)
        elif kind == "caveat_head":
            add(nl + line.upper(), bold(size - 2), c["orange"], para(before=8, after=2))
        elif kind == "source":
            add(nl + line, NSFont.systemFontOfSize_weight_(size - 2, 0.0), c["faint"],
                para(before=4))
        elif kind == "file":
            add(nl + line, NSFont.monospacedSystemFontOfSize_weight_(size - 1.5, 0.5),
                c["purple"], para(before=8, after=3))
        elif kind == "code":
            add(nl + line, mono, c["text"], para(indent=8))
        elif kind == "comment":
            add(nl + line, mono, c["teal"], para(indent=8))
        else:
            rich(nl + line, sys_font(size), c["text"], para(before=1, line=1.05))
    return out


def _quit() -> None:
    PIDFILE.unlink(missing_ok=True)
    NSApp.terminate_(None)


class Bubble(NSPanel):
    def canBecomeKeyWindow(self):          # selection and keys work...
        return True

    def canBecomeMainWindow(self):         # ...without activating the app
        return False

    def cancelOperation_(self, sender):    # Esc
        _quit()

    def sendEvent_(self, event):           # ← → before the text view takes them
        if event.type() == KEY_DOWN and event.keyCode() in (LEFT, RIGHT):
            self.delegate().step_(-1 if event.keyCode() == LEFT else 1)
            return
        objc.super(Bubble, self).sendEvent_(event)


class Viewer(NSObject):
    def initWith_(self, answers):
        self = objc.super(Viewer, self).init()
        self.answers = answers
        self.i = len(answers) - 1
        self.screen = NSScreen.mainScreen().visibleFrame()
        self.max_h = self.screen.size.height * HEIGHT_SHARE
        self.text_w = WIDTH - 2 * PAD
        h = 120
        panel = Bubble.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, WIDTH, h), BORDERLESS | NONACTIVATING, NSBackingStoreBuffered, False)
        panel.setLevel_(FLOATING_LEVEL)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setAlphaValue_(ALPHA)
        panel.setHidesOnDeactivate_(False)
        panel.setDelegate_(self)
        self.panel = panel

        fx = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, h))
        fx.setMaterial_(13)        # HUD window
        fx.setBlendingMode_(0)     # behind window
        fx.setState_(1)            # always active
        fx.setWantsLayer_(True)
        fx.layer().setCornerRadius_(10)
        fx.layer().setMasksToBounds_(True)
        panel.setContentView_(fx)

        top = h - PAD - TITLE_H
        x = PAD
        self.prev = self.next = None
        if len(answers) > 1:
            self.prev = self.small_button("‹", "older:", x, top)
            self.next = self.small_button("›", "newer:", x + 18, top)
            fx.addSubview_(self.prev)
            fx.addSubview_(self.next)
            x += 40
        self.title = NSTextField.labelWithString_("")
        self.title.setFont_(NSFont.systemFontOfSize_weight_(FONT_SIZE - 0.5, 0.3))
        self.title.setTextColor_(NSColor.secondaryLabelColor())
        self.title.setFrame_(NSMakeRect(x, top, WIDTH - x - PAD - 24, TITLE_H))
        self.title.setAutoresizingMask_(PIN_TOP)
        self.title.cell().setLineBreakMode_(4)      # truncate the tail
        fx.addSubview_(self.title)
        fx.addSubview_(self.small_button("✕", "close:", WIDTH - PAD - 20, top))

        scroll_h = h - TITLE_H - 2 * PAD - 2
        self.scroll = NSScrollView.alloc().initWithFrame_(
            NSMakeRect(PAD, PAD, self.text_w, scroll_h))
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setDrawsBackground_(False)
        self.scroll.setBorderType_(0)
        self.scroll.setAutoresizingMask_(GROW_H)
        self.tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, self.text_w, 10))
        self.tv.setEditable_(False)
        self.tv.setSelectable_(True)
        self.tv.setDrawsBackground_(False)
        self.tv.textContainer().setWidthTracksTextView_(True)
        self.scroll.setDocumentView_(self.tv)
        fx.addSubview_(self.scroll)
        self.show()
        return self

    @objc.python_method
    def small_button(self, label, action, x, y):
        b = NSButton.buttonWithTitle_target_action_(label, self, action)
        b.setBordered_(False)
        arrow = label in ("‹", "›")
        b.setFont_(NSFont.systemFontOfSize_(FONT_SIZE + (2 if arrow else -1)))
        b.setFrame_(NSMakeRect(x, y, 18 if arrow else 20, TITLE_H))
        b.setAutoresizingMask_(PIN_TOP)
        return b

    @objc.python_method
    def show(self):
        answer = self.answers[self.i]
        n = len(self.answers)
        self.title.setStringValue_(heading(answer, self.i, n))
        if self.prev is not None:
            self.prev.setEnabled_(self.i > 0)
            self.next.setEnabled_(self.i < n - 1)
        self.tv.textStorage().setAttributedString_(styled(answer.get("text", ""), answer.get("title", "")))
        lm, tc = self.tv.layoutManager(), self.tv.textContainer()
        lm.ensureLayoutForTextContainer_(tc)
        text_h = lm.usedRectForTextContainer_(tc).size.height + 8
        height = min(self.max_h, text_h + TITLE_H + 2 * PAD + 2)
        s = self.screen
        self.panel.setFrame_display_(NSMakeRect(
            s.origin.x + s.size.width - WIDTH - MARGIN,
            s.origin.y + s.size.height - height - MARGIN, WIDTH, height), True)
        scroll_h = height - TITLE_H - 2 * PAD - 2
        self.tv.setFrame_(NSMakeRect(0, 0, self.text_w, max(text_h, scroll_h)))
        self.tv.scrollRangeToVisible_((0, 0))

    def step_(self, delta):
        i = max(0, min(len(self.answers) - 1, self.i + delta))
        if i != self.i:
            self.i = i
            self.show()

    def older_(self, sender):
        self.step_(-1)

    def newer_(self, sender):
        self.step_(1)

    def close_(self, sender):
        _quit()


def main(path: str) -> None:
    import menubar
    if menubar.close_bubble():               # fn+F3 again: close
        return
    why = menubar.held()
    if why:                                  # screen shared / presenting: not now
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} bubble held: {why}", file=sys.stderr)
        return
    answers = load_answers(Path(path))
    if not answers:
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} bubble: no answers yet", file=sys.stderr)
        return
    PIDFILE.write_text(str(os.getpid()))
    menubar.set_status(unread=False)         # the icon's "new answer" dot goes away

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(ACCESSORY)
    viewer = Viewer.alloc().initWith_(answers)
    viewer.panel.orderFrontRegardless()
    viewer.panel.makeKeyWindow()
    try:
        app.run()
    finally:
        PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main(sys.argv[1])
