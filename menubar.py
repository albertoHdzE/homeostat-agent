"""The menu bar icon: shows that Homeostat is running, and what it is doing.

Started by the agent (main.py --role mini|ultra) as a child process. The agent
writes data/status.json with set_status(); this process reads it every second
and updates the icon and its menu. It exits when the agent exits.

    Mini   ◎ idle · ◉ 3  (screenshots in the batch) · ↑ sending
    Ultra  ◎ idle · ⚙ working on a batch

The icon is a template image: it follows the light/dark menu bar like the
system icons. No Dock icon, no sound, no window.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STATUS = DATA / "status.json"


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


def describe(st: dict) -> tuple[str, str, list[str]]:
    """(SF Symbol, text beside the icon, status lines for the menu)."""
    role = st.get("role", "mini")
    lines = []
    if role == "ultra":
        working, queued = st.get("working"), st.get("queued", 0)
        if working:
            lines.append(f"Working on a batch ({st.get('working_shots', '?')} screenshots)")
            if queued:
                lines.append(f"{queued} more waiting")
            symbol = "gearshape.2"
        else:
            lines.append("Waiting for batches from the Mini")
            symbol = "circle.hexagongrid"
        if st.get("last"):
            lines.append(f"Last: {st['last']}")
        return symbol, "", lines

    shots, sending = st.get("shots", 0), st.get("sending", 0)
    ultra = st.get("ultra")
    if sending:
        symbol = "arrow.up.circle"
        lines.append("Sending / waiting for the answer")
    elif shots:
        symbol = "circle.hexagongrid.fill"
        lines.append(f"{shots} screenshot{'s' if shots != 1 else ''} in this batch (fn+F7 sends)")
    else:
        symbol = "circle.hexagongrid"
        lines.append("Ready: fn+F6 capture, fn+F7 send")
    if ultra is True:
        lines.append("Mac Studio connected")
    elif ultra is False:
        lines.append("Mac Studio not reachable: answers are made here")
    if st.get("last"):
        lines.append(f"Last: {st['last']}")
    return symbol, (str(shots) if shots and not sending else ""), lines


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
            self.seen = None
            self.refresh_(None)
            return self

        @objc.python_method
        def image(self, name):
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "Homeostat")
            if img is not None:
                img.setTemplate_(True)
            return img

        def refresh_(self, timer):
            if os.getppid() != parent:          # the agent is gone
                NSApplication.sharedApplication().terminate_(None)
                return
            try:
                st = json.loads(STATUS.read_text())
            except (OSError, ValueError):
                st = {}
            st.setdefault("role", role)
            key = json.dumps(st, sort_keys=True)
            if key == self.seen:
                return
            self.seen = key
            symbol, text, lines = describe(st)
            button = self.item.button()
            button.setImage_(self.image(symbol))
            button.setTitle_(f" {text}" if text else "")
            button.setToolTip_("Homeostat")
            self.item.setMenu_(self.build(lines))

        @objc.python_method
        def build(self, lines):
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
                self.add(menu, "Show last answer   fn+F3", "showAnswer:")
            self.add(menu, "Open log", "openLog:")
            self.add(menu, "Restart Homeostat", "restart:")
            return menu

        @objc.python_method
        def add(self, menu, title, action):
            it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
            it.setTarget_(self)
            menu.addItem_(it)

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
        1.0, controller, "refresh:", None, True)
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
