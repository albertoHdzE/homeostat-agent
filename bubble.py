"""The answer bubble: a small floating panel with the last answer.

Started by the Mini agent on fn+F3 (python bubble.py data/last_answer.json)
and closed by fn+F3 again, Esc, or its close button. It does not take focus
away from the app you are in (a non-activating panel), has no Dock icon, and
makes no sound. Text can be scrolled, selected and copied; code is shown in a
monospaced font.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
ALPHA = 0.93
BORDERLESS, NONACTIVATING = 0, 1 << 7
FLOATING_LEVEL = 3
ACCESSORY = 1
FONT_SIZE = 11.5
PIDFILE = Path(__file__).resolve().parent / "data" / "bubble.pid"


class Bubble(NSPanel):
    def canBecomeKeyWindow(self):          # selection and Esc work...
        return True

    def canBecomeMainWindow(self):         # ...without activating the app
        return False

    def cancelOperation_(self, sender):    # Esc
        PIDFILE.unlink(missing_ok=True)
        NSApp.terminate_(None)


class Closer(NSObject):
    def close_(self, sender):
        PIDFILE.unlink(missing_ok=True)
        NSApp.terminate_(None)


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
    PIDFILE.write_text(str(os.getpid()))
    answer = json.loads(Path(path).read_text())
    head = " · ".join(x for x in (answer.get("at"), answer.get("title")) if x)
    if answer.get("telegram_error"):
        head += "  (not on Telegram)"

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(ACCESSORY)

    screen = NSScreen.mainScreen().visibleFrame()
    max_h = screen.size.height * HEIGHT_SHARE
    text_w = WIDTH - 2 * PAD

    tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, text_w, 10))
    tv.setEditable_(False)
    tv.setSelectable_(True)
    tv.setDrawsBackground_(False)
    tv.textStorage().setAttributedString_(styled(answer.get("text", "")))
    tv.textContainer().setWidthTracksTextView_(True)
    tv.layoutManager().ensureLayoutForTextContainer_(tv.textContainer())
    text_h = tv.layoutManager().usedRectForTextContainer_(tv.textContainer()).size.height + 8

    title_h = 18
    height = min(max_h, text_h + title_h + 2 * PAD + 2)
    x = screen.origin.x + screen.size.width - WIDTH - MARGIN
    y = screen.origin.y + screen.size.height - height - MARGIN

    panel = Bubble.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(x, y, WIDTH, height), BORDERLESS | NONACTIVATING, NSBackingStoreBuffered, False)
    panel.setLevel_(FLOATING_LEVEL)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setAlphaValue_(ALPHA)
    panel.setHidesOnDeactivate_(False)

    fx = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, height))
    fx.setMaterial_(13)        # HUD window
    fx.setBlendingMode_(0)     # behind window
    fx.setState_(1)            # always active
    fx.setWantsLayer_(True)
    fx.layer().setCornerRadius_(10)
    fx.layer().setMasksToBounds_(True)
    panel.setContentView_(fx)

    title = NSTextField.labelWithString_(head or "Last answer")
    title.setFont_(NSFont.systemFontOfSize_weight_(FONT_SIZE - 0.5, 0.3))
    title.setTextColor_(NSColor.secondaryLabelColor())
    title.setFrame_(NSMakeRect(PAD, height - PAD - title_h, WIDTH - 2 * PAD - 28, title_h))
    fx.addSubview_(title)

    closer = Closer.alloc().init()
    button = NSButton.buttonWithTitle_target_action_("✕", closer, "close:")
    button.setBordered_(False)
    button.setFrame_(NSMakeRect(WIDTH - PAD - 20, height - PAD - title_h, 20, title_h))
    button.setFont_(NSFont.systemFontOfSize_(FONT_SIZE - 1))
    fx.addSubview_(button)

    scroll_h = height - title_h - 2 * PAD - 2
    scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(PAD, PAD, text_w, scroll_h))
    scroll.setHasVerticalScroller_(True)
    scroll.setDrawsBackground_(False)
    scroll.setBorderType_(0)
    tv.setFrame_(NSMakeRect(0, 0, text_w, max(text_h, scroll_h)))
    scroll.setDocumentView_(tv)
    fx.addSubview_(scroll)

    panel.orderFrontRegardless()
    panel.makeKeyWindow()
    try:
        app.run()
    finally:
        PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main(sys.argv[1])
