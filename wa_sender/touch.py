"""Back, Home, opening and closing WhatsApp and deleting text, all as simulated touches
(used in Gboard mode) instead of key events and `am` commands."""

import re
import unicodedata

from .gboard import GboardError, GboardTyper


class Touch:
    def __init__(self, driver):
        self.d = driver
        self.adb = driver.adb
        self.log = driver.log
        self._size = None
        self._gestures = None

    @property
    def size(self):
        if self._size is None:
            found = re.findall(r"(\d+)x(\d+)", self.adb.shell("wm", "size") or "")
            if not found:
                return 1080, 2340
            self._size = tuple(map(int, found[-1]))         # an override size comes last
        return self._size

    @property
    def gestures(self):
        """Does the phone use swipe gestures (not the three navigation buttons)?"""
        if self._gestures is None:
            mode = (self.adb.shell("settings", "get", "secure", "navigation_mode") or "").strip()
            self._gestures = mode == "2"
            if not self._gestures:
                self.log.warning("the phone does not use swipe navigation; Back and Home are sent "
                                 "as key events. Turn on swipe gestures to have them touched")
        return self._gestures

    def back(self):
        """Swipe in from the left edge."""
        if not self.gestures:
            return self.adb.keyevent("KEYCODE_BACK")
        w, h = self.size
        self.adb.swipe(2, h * 0.45, w * 0.4, h * 0.45, 150)

    def home(self):
        """Swipe up from the bottom edge."""
        if not self.gestures:
            return self.adb.keyevent("KEYCODE_HOME")
        w, h = self.size
        self.adb.swipe(w / 2, h - 5, w / 2, h * 0.45, 120)

    def _icon(self, screen):
        label = re.escape(self.d.cfg["whatsapp_label"])     # "WhatsApp, has 3 notifications"
        return next((n for n in screen.nodes
                     if n.package and re.search(self.d.cfg["launcher_package"], n.package)
                     and re.fullmatch(label + r"(,.*)?", (n.text or n.desc).strip(), re.S)), None)

    def open_whatsapp(self, screen=None):
        """Tap WhatsApp's icon on the home screen. False if it is not there."""
        for attempt in range(3):
            if screen is not None and not screen.find(self.d.sel["recents"]):
                icon = self._icon(screen)
                if icon:
                    self.d.tap(icon, "WhatsApp's icon")
                    return True
            self.d.home()                   # also goes from another page to the first one
            self.d.sleep(1)
            screen = self.d._settled_screen()
        icon = None if screen.find(self.d.sel["recents"]) else self._icon(screen)
        if icon:
            self.d.tap(icon, "WhatsApp's icon")
        return bool(icon)

    def close_whatsapp(self):
        """Open the recent apps and swipe WhatsApp away, which ends it. False if that failed."""
        if not self.gestures:
            return False
        w, h = self.size
        for attempt in range(3):
            screen = self.d.screen()
            if not screen.find(self.d.sel["recents"]):
                if not screen.has_package(self.d.pkg):      # its card is in the middle only from inside it
                    if not self.open_whatsapp(screen):
                        return False
                    self.d.sleep(1)
                self.d.pause()
                self.log.info("opening the recent apps (swipe up and hold)")
                self.adb.drag([(w / 2, h - 3)] + [(w / 2, h * f) for f in (.98, .94, .9, .855, .81, .77)], 1)
                self.d.sleep(1)
                screen = self.d._settled_screen()
            card = self._card(screen)
            if card is None:
                self.d.home()
                self.d.sleep(1)
                continue
            self.d.pause()
            self.log.info("swiping WhatsApp away")
            x, y = card.center
            self.adb.swipe(x, y, x, h * 0.06, 200)
            self.d.sleep(1.5)
            screen = self.d.screen()
            if self._card(screen) is None and not screen.has_package(self.d.pkg):
                self.d.home()
                self.d.sleep(1)
                return True
        return False

    def _card(self, screen):
        """WhatsApp's card in the recent apps."""
        if not screen.find(self.d.sel["recents"]):
            return None
        named = [n for n in screen.nodes if (n.text or n.desc).strip() == self.d.cfg["whatsapp_label"]]
        return max(named, key=lambda n: n.bounds[3] - n.bounds[1], default=None)

    # ---------- deleting ----------

    def tap_text_end(self, entry, text, other_side=False):
        """Put the cursor at the end of the text: the lower left corner for Hebrew. (Tapping in
        the middle of it may also open the spelling popup of a word.)"""
        letters = [unicodedata.bidirectional(c) for c in (text.strip().splitlines() or [""])[-1]]
        rtl = next((b != "L" for b in letters if b in ("L", "R", "AL")), False)
        x1, y1, x2, y2 = entry.bounds
        self.adb.tap(x1 + 12 if rtl != other_side else x2 - 12, max(y1, y2 - 25))
        self.d.sleep(0.4)

    def clear_entry(self):
        """Delete everything in the message box with Gboard's delete key. True if it is empty."""
        d, typer = self.d, GboardTyper(self.d)
        before, stuck = None, 0
        for _ in range(self.d.cfg["max_delete_swipes"]):
            entry = d.screen().first(d.sel["message_entry"])
            if entry is None:               # e.g. the spelling popup is in front
                self.back()
                d.sleep(0.6)
                stuck += 1
            else:
                text = d._entry_text(entry)
                if not text:
                    return True
                if before is None or len(text) >= before:
                    if before is not None:
                        stuck += 1
                    self.tap_text_end(entry, text, other_side=stuck % 2 == 1)
                before = len(text)
                try:
                    typer.delete(many=len(text) > 1)
                except GboardError as e:
                    self.log.info("delete key not usable yet (%s)", e)
                    stuck += 1
                d.sleep(0.3)
            if stuck > 6:
                break
        return False
