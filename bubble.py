"""The answer bubble: a small floating panel with the answers.

Started by the Mini agent on fn+F3 (python bubble.py data/last_answer.json)
or from the menu bar icon; started again it closes (one bubble at a time).
It opens on the newest answer; ‹ › (or the ← → keys) step through earlier
ones, kept in data/answers/. Esc or ✕ closes it.

It does not take focus away from the app you are in (a non-activating
panel), has no Dock icon, and makes no sound. Text can be scrolled, selected
and copied; code is shown in a monospaced font.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import objc
from AppKit import (NSApp, NSApplication, NSBackingStoreBuffered, NSButton, NSColor,
                    NSFont, NSMakeRect, NSMutableAttributedString, NSPanel,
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
PIDFILE = ROOT / "data" / "bubble.pid"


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


def styled(text: str) -> NSMutableAttributedString:
    """Body text in the system font; ``` fenced code in a monospaced font."""
    body = {"NSFont": NSFont.systemFontOfSize_(FONT_SIZE),
            "NSColor": NSColor.labelColor()}
    code = {"NSFont": NSFont.monospacedSystemFontOfSize_weight_(FONT_SIZE - 1, 0.0),
            "NSColor": NSColor.labelColor()}
    out = NSMutableAttributedString.alloc().init()
    in_code = False
    for line in text.splitlines(keepends=True):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        out.appendAttributedString_(
            NSAttributedString.alloc().initWithString_attributes_(line, code if in_code else body))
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
        self.tv.textStorage().setAttributedString_(styled(answer.get("text", "")))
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


def _close_open_bubble() -> bool:
    """fn+F3 and the menu bar both toggle: if a bubble is open, close it."""
    try:
        pid = int(PIDFILE.read_text())
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True).stdout
    except (OSError, ValueError):
        return False
    if "bubble.py" not in cmd or pid == os.getpid():
        return False
    os.kill(pid, 15)
    PIDFILE.unlink(missing_ok=True)
    return True


def main(path: str) -> None:
    if _close_open_bubble():
        return
    answers = load_answers(Path(path))
    if not answers:
        return
    PIDFILE.write_text(str(os.getpid()))
    try:
        import menubar
        menubar.set_status(unread=False)        # the icon's "new answer" dot goes away
    except Exception:
        pass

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
