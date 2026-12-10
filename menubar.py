"""The menu bar icon: shows that Homeostat is running, and what it is doing.

Started by the agent (main.py --role mini|ultra) as a child process. The agent
writes data/status.json with set_status(); this process reads it every second
and updates the icon and its menu. It exits when the agent exits.

    Mini   idle · ◉ 3 (screenshots in the batch) · slow pulse while the batch
           is worked on · a brief ✓ when done · • until the answer is read
    Ultra  idle · slow pulse while working on a batch

The menu also turns Telegram delivery on or off (data/settings.json): with it
off, answers only go to the clipboard and the fn+F3 bubble.

While the screen is shared (Zoom, Teams, Google Meet and other calls), or with
"Hold the bubble while presenting" on, the bubble stays closed and the icon
shows no count, pulse, ✓ or dot. Answers are still saved for fn+F3 after.

The icon is a template image: it follows the light/dark menu bar like the
system icons. No Dock icon, no sound, no window.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STATUS = DATA / "status.json"
SETTINGS = DATA / "settings.json"
PULSE_SECONDS = 1.8     # one slow breath of the icon while a batch is worked on
DONE_SECONDS = 2.5      # the ✓ shown when a batch finishes, before the dot


def set_status(path: Path = STATUS, **fields) -> None:
    """Merge fields into the status file (atomic; never raises)."""
    try:
        cur = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        cur = {}
    cur.update(fields)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False))
        tmp.replace(path)
    except OSError:
        pass


# Windows that call apps and browsers show only while you share your screen:
# Zoom's share toolbar, Teams' sharing control bar, Chrome/Edge/Brave's "…is
# sharing your screen" bar (Google Meet), Firefox's sharing indicator, etc.
SHARING_RE = re.compile(
    r"is sharing (your|a|this|the|an) (entire )?(screen|window|tab|application)"
    r"|sharing indicator|share (toolbar|statusbar)|sharing control bar"
    r"|you('| a)re (screen )?(sharing|presenting)|presenter toolbar", re.I)
PIDFILE = DATA / "bubble.pid"


def screen_sharing() -> str:
    """The app sharing this Mac's screen right now, or "" (best effort)."""
    try:
        import Quartz
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []
    except Exception:
        return ""
    for w in windows:
        if SHARING_RE.search(str(w.get("kCGWindowName") or "")):
            return str(w.get("kCGWindowOwnerName") or "a call")
    return ""


def held() -> str:
    """Why the bubble is held back now ("" when it may show): the screen is
    shared, or "Hold while presenting" is on in the menu."""
    if setting("hold", False):
        return "presenting"
    return screen_sharing()


def close_bubble() -> bool:
    """Close the bubble if it is open."""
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


def setting(name: str, default=None, path: Path = SETTINGS):
    """A user setting from data/settings.json (changed from the menu)."""
    try:
        return json.loads(path.read_text()).get(name, default)
    except (OSError, ValueError):
        return default


def set_setting(name: str, value, path: Path = SETTINGS) -> None:
    set_status(path, **{name: value})


def describe(st: dict) -> dict:
    """What the icon shows: symbol, text beside it, menu lines, and whether it
    pulses (work in progress)."""
    role = st.get("role", "mini")
    lines = []
    if role == "ultra":
        working, queued = st.get("working"), st.get("queued", 0)
        if working:
            lines.append(f"Working on a batch ({st.get('working_shots', '?')} screenshots)")
            if queued:
                lines.append(f"{queued} more waiting")
        else:
            lines.append("Waiting for batches from the Mini")
        if st.get("last"):
            lines.append(f"Last: {st['last']}")
        return {"symbol": "circle.hexagongrid", "text": "", "lines": lines,
                "pulse": bool(working)}

    shots, sending, ultra = st.get("shots", 0), st.get("sending", 0), st.get("ultra")
    symbol, text = "circle.hexagongrid", ""
    if sending:
        lines.append("Working on your batch…")
    elif shots:
        symbol, text = "circle.hexagongrid.fill", str(shots)
        lines.append(f"{shots} screenshot{'s' if shots != 1 else ''} in this batch (fn+F7 sends)")
    else:
        lines.append("Ready: fn+F6 capture, fn+F7 send")
    if st.get("error") and not sending:
        symbol = "exclamationmark.triangle"
        lines.append(f"Problem: {st['error'][:80]}")
    elif st.get("unread") and not sending and not shots:
        text = "•"                                   # a new answer waits in the bubble
        lines.append("New answer: fn+F3 to read it")
    if ultra is True:
        lines.append("Mac Studio: reached at the last check")
    elif ultra is False:
        lines.append("Mac Studio: not reached at the last check (answers made here)")
    if st.get("last"):
        lines.append(f"Last: {st['last']}")
    return {"symbol": symbol, "text": text, "lines": lines, "pulse": bool(sending)}


def main(role: str) -> None:
    import objc
    from AppKit import (NSApplication, NSImage, NSMenu, NSMenuItem, NSStatusBar,
                        NSVariableStatusItemLength)
    from Foundation import NSObject, NSTimer

    parent = os.getppid()
    log_file = DATA / "logs" / f"{role}.log"

    class Controller(NSObject):
        def init(self):
            self = objc.super(Controller, self).init()
            self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(
                NSVariableStatusItemLength)
            self.item.button().setToolTip_("Homeostat")
            self.seen = None
            self.view = {"pulse": False}
            self.ticks = 0
            self.done_until = 0.0
            self.held = ""
            self.poll()
            return self

        @objc.python_method
        def image(self, name):
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "Homeostat")
            if img is not None:
                img.setTemplate_(True)
            return img

        def tick_(self, timer):
            """20 times a second: the pulse; every half second: the status."""
            self.ticks += 1
            if self.ticks % 30 == 0:            # every 1.5 s: is the screen shared?
                held_now = held()
                if held_now != self.held:
                    self.held = held_now
                    if held_now:
                        close_bubble()
                    self.seen = None            # redraw and rebuild the menu
            if self.ticks % 10 == 0:
                if os.getppid() != parent:          # the agent is gone
                    NSApplication.sharedApplication().terminate_(None)
                    return
                self.poll()
            button = self.item.button()
            if self.view["pulse"] and not self.held:
                phase = (time.monotonic() % PULSE_SECONDS) / PULSE_SECONDS
                button.setAlphaValue_(0.675 + 0.325 * math.cos(2 * math.pi * phase))
            elif button.alphaValue() != 1.0:
                button.setAlphaValue_(1.0)
            if self.done_until and time.monotonic() > self.done_until:
                self.done_until = 0.0
                self.draw()

        @objc.python_method
        def poll(self):
            try:
                st = json.loads(STATUS.read_text())
            except (OSError, ValueError):
                st = {}
            st.setdefault("role", role)
            st["telegram"] = setting("telegram", True)
            st["held"] = self.held
            key = json.dumps(st, sort_keys=True)
            if key == self.seen:
                return
            self.seen = key
            was_pulsing = self.view["pulse"]
            self.view = describe(st)
            if was_pulsing and not self.view["pulse"] and role == "mini":
                self.done_until = time.monotonic() + DONE_SECONDS     # a brief ✓
            self.draw()
            lines = list(self.view["lines"])
            if self.held == "presenting":
                lines.insert(0, "Presenting: bubble and signals held")
            elif self.held:
                lines.insert(0, f"Screen shared ({self.held}): bubble and signals held")
            self.item.setMenu_(self.build(lines, st["telegram"]))

        @objc.python_method
        def draw(self):
            button = self.item.button()
            if self.held:                       # nothing that draws the eye on a shared screen
                button.setImage_(self.image("circle.hexagongrid"))
                button.setTitle_("")
                return
            if self.done_until and not self.view["pulse"]:
                button.setImage_(self.image("checkmark.circle"))
                button.setTitle_("")
                return
            button.setImage_(self.image(self.view["symbol"]))
            text = self.view["text"]
            button.setTitle_(f" {text}" if text else "")

        @objc.python_method
        def build(self, lines, telegram):
            menu = NSMenu.alloc().init()
            menu.setAutoenablesItems_(False)
            head = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"Homeostat · {'Mac Studio' if role == 'ultra' else 'Mini'}", None, "")
            head.setEnabled_(False)
            menu.addItem_(head)
            for line in lines:
                it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(line, None, "")
                it.setEnabled_(False)
                menu.addItem_(it)
            menu.addItem_(NSMenuItem.separatorItem())
            if role == "mini":
                self.add(menu, "Show answers   fn+F3", "showAnswer:")
            tg = self.add(menu, "Send answers to Telegram", "toggleTelegram:")
            tg.setState_(1 if telegram else 0)
            hold = self.add(menu, "Hold the bubble while presenting", "toggleHold:")
            hold.setState_(1 if setting("hold", False) else 0)
            menu.addItem_(NSMenuItem.separatorItem())
            self.add(menu, "Open log", "openLog:")
            self.add(menu, "Restart Homeostat", "restart:")
            return menu

        @objc.python_method
        def add(self, menu, title, action):
            it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
            it.setTarget_(self)
            menu.addItem_(it)
            return it

        def toggleTelegram_(self, sender):
            set_setting("telegram", not setting("telegram", True))
            self.poll()

        def toggleHold_(self, sender):
            set_setting("hold", not setting("hold", False))
            self.ticks = 29                     # re-check on the next tick

        def showAnswer_(self, sender):
            subprocess.Popen([sys.executable, str(ROOT / "bubble.py"),
                              str(DATA / "last_answer.json")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def openLog_(self, sender):
            subprocess.Popen(["open", "-a", "Console", str(log_file)])

        def restart_(self, sender):
            subprocess.Popen(["launchctl", "kickstart", "-k",
                              f"gui/{os.getuid()}/com.homeostat.{role}"])

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)          # accessory: no Dock icon
    controller = Controller.alloc().init()
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        0.05, controller, "tick:", None, True)
    app.run()


def start(role: str):
    """Launch the icon as a child of the agent; None if it is turned off."""
    if os.getenv("HOMEOSTAT_MENUBAR", "1") in ("0", "false", "no"):
        return None
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps({"role": role}))     # fresh: nothing left from the last run
    return subprocess.Popen([sys.executable, str(Path(__file__)), role],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "mini")
