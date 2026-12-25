"""Typing by tapping the keys of Gboard, the on-screen keyboard - including its emoji panel.

Keys are found by reading the keyboard's windows (Adb.keyboard_ui), so no positions are
stored and any size/theme works. What Gboard cannot type (e.g. emoji it does not have) is
typed with ADBKeyboard.
"""

import json
import logging
import os
import re

from .screen_reader import ReaderError
from .ui import Screen

IME = "com.google.android.inputmethod.latin/"
LETTER_KEY = re.compile(r"^[A-D]\d\d$")
RTL = re.compile("[\u0590-\u08ff]")
MIRRORED = str.maketrans("()[]{}<>", ")(][}{><")
# Characters behind a long press: {character: key to hold}
HOLD = {c: key for key, chars in {"-": "–—·", "^": "←↑↓→", '"': "“”„״", "'": "‘’‚׳",
                                  ".": "…", "?": "¿", "!": "¡"}.items() for c in chars}
# Labels of the Enter key when it makes a new line. If WhatsApp is set to "Enter is send" the
# key is labelled "Send": it must never be tapped then.
ENTER = ("enter", "היכנס")
TONES = re.compile("[\U0001F3FB-\U0001F3FF]")
# Order of the emoji in Gboard's panel: tells which category to open and how far to scroll
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gboard_emoji.json"),
          encoding="utf-8") as _f:
    _PANEL = json.load(_f)


class GboardError(RuntimeError):
    """Gboard did not behave as expected."""


class CannotType(GboardError):
    """Gboard has no key / emoji for this character."""


def plain(emoji):
    """Without the invisible "show as emoji" mark, which phones add or leave out freely."""
    return emoji.replace("\ufe0f", "")


CATEGORIES = len(_PANEL["tab_starts"]) + 2      # and the recent ones, and the flags
INDEX = {plain(e): i for i, e in reversed(list(enumerate(_PANEL["order"])))}
INDEX["\U0001F389"] = _PANEL["tab_starts"][5]     # party popper: listed twice, first in "activities"


def is_emoji(char):
    return len(plain(char)) > 1 and not char.isalpha() and "\u0590" > char[0] and "\u20e3" in char \
        or any(ord(c) >= 0x1F000 for c in char) or plain(char) in INDEX and not char.isascii()


class Keyboard:
    """One reading of the keyboard."""

    def __init__(self, xml):
        self.nodes = [n for doc in xml.split("<?xml")[1:] for n in Screen("<?xml" + doc, "").nodes]
        keys = [n for n in self.nodes if LETTER_KEY.match(n.rid.split("/")[-1])]
        self.chars = {}
        for n in self.nodes:
            if len(n.desc) == 1:
                x, y = n.center
                for k in keys:              # only real keys, not word suggestions
                    if k.bounds[0] <= x <= k.bounds[2] and k.bounds[1] <= y <= k.bounds[3]:
                        self.chars.setdefault(n.desc, k)
        space = self.key("space")
        # with a Hebrew/Arabic keyboard the brackets' labels are the mirror image of what they type
        # (the space bar shows the language's own name; its label is in the phone's language)
        if space and any(RTL.search(n.text + n.desc) for n in self.nodes
                         if n is not space and space.bounds[0] <= n.center[0] <= space.bounds[2]
                         and space.bounds[1] <= n.center[1] <= space.bounds[3]):
            self.chars = {c.translate(MIRRORED): k for c, k in self.chars.items()}
        if space:
            self.chars[" "] = space

    def key(self, name):
        return next((n for n in self.nodes if n.rid.endswith("/key_pos_" + name)), None)

    @property
    def is_letters(self):
        return self.key("switch_to_symbol") is not None

    @property
    def is_emoji_panel(self):
        # its bottom row (with the "letters" key) hides while scrolling down
        return self.key("space") is None and (self.key("back_to_prime") is not None
                                              or len(self.emoji()) >= 8)

    def emoji(self):
        """{emoji: [cells]}. Never the stickers above the recent emoji: tapping one could
        send it at once. Their labels are whole sentences naming two emoji."""
        cells = {}
        for n in self.nodes:
            words = n.desc.split()
            found = [w for w in words if is_emoji(w)]
            if len(words) <= 3 and len(found) == 1 and n.bounds[3] - n.bounds[1] > 60:
                cells.setdefault(plain(found[0]), []).append(n)
        return cells

    def top_row(self):
        """(category buttons in order, button that closes the panel). In Hebrew the row runs
        right to left. Not all categories may be visible: the row scrolls."""
        cells = {id(n) for ns in self.emoji().values() for n in ns}
        rows = {}
        for n in self.nodes:
            w, h = n.bounds[2] - n.bounds[0], n.bounds[3] - n.bounds[1]
            if n.desc and id(n) not in cells and w == h > 0:
                rows.setdefault(n.center[1] // 10, []).append(n)
        row = sorted(max(rows.values(), key=len, default=[]), key=lambda n: n.center[0])
        size = min((n.bounds[2] - n.bounds[0] for n in row), default=0)
        close = [n for n in row if n.bounds[2] - n.bounds[0] > size]
        row = [n for n in row if n not in close]
        # the categories are evenly spaced; a search button may stand apart from them
        gaps = [b.center[0] - a.center[0] for a, b in zip(row, row[1:])]
        groups = [row[:1]]
        for n, gap in zip(row[1:], gaps):
            if gap > 1.5 * min(gaps):
                groups.append([])
            groups[-1].append(n)
        tabs = max(groups, key=len)
        if len(tabs) < 4 or not close:
            raise GboardError("emoji categories not found")
        if close[0].center[0] > tabs[-1].center[0]:
            tabs.reverse()
        return tabs, close[0]


class GboardTyper:
    def __init__(self, driver):
        self.d = driver
        self.adb = driver.adb
        self.kb = None              # last reading, while it is still valid
        self.log = driver.log

    def read(self):
        self.d.sleep(self.d.cfg["keyboard_react"])      # else it is read before it changes
        xml = self.adb.keyboard_ui()
        if not xml:
            raise GboardError("the on-screen keyboard could not be read")
        self.kb = Keyboard(xml)
        return self.kb

    def _tap(self, node):
        cfg = self.d.cfg
        try:
            self.adb.quick_tap(*node.center, 1000 * self.d.uniform(cfg["key_press_min"], cfg["key_press_max"]))
        except ReaderError as e:
            raise GboardError(f"tapping a key failed: {e}")

    def _hold(self, node):
        x, y = node.center
        self.adb.swipe(x, y, x, y, 750)

    def _switch(self, node, what):
        if node is None:
            raise GboardError(f"Gboard key not found: {what}")
        self._tap(node)
        return self.read()

    # ---------- characters ----------

    def type_char(self, char):
        """Type one character; raises CannotType if Gboard doesn't have it."""
        if char not in HOLD and is_emoji(char):
            return self._type_emoji(char)
        kb = self.kb or self.read()
        if kb.is_emoji_panel:
            kb = self._leave_panel(kb)
        if char in ("\n", "\r\n", "\r"):
            enter = kb.key("ime_action")
            if enter is None or enter.desc.strip().lower() not in ENTER:
                raise CannotType("the Enter key does not make a new line")
            self._tap(enter)
            self.kb = None
            return
        if char not in kb.chars and char in HOLD:
            return self._type_held(kb, char)
        if char not in kb.chars:
            kb = self._letters_with(kb, char) if char.isalpha() else self._symbols_with(kb, char)
        self._tap(kb.chars[char])
        # After most keys Gboard may change by itself (capitals, back to letters...): read it
        # again before the next one, unless it surely stays the same.
        stays = (char.isalpha() and (char.lower() == char.upper() or "a" in kb.chars)
                 or char.isdigit() or char == " " and "\u05d0" in kb.chars)
        if not stays:
            self.kb = None

    def _type_held(self, kb, char):
        """Hold the key, slide to the character in the row that pops up, let go."""
        key = HOLD[char]
        if kb.is_letters or key not in kb.chars:
            # not the same key on the letters page: the Hebrew "-" there offers a digit
            kb = self._symbols_with(kb, key, leave_letters=True)
        x, y = kb.chars[key].center
        self.kb = None
        hit = None
        self.adb.shell("input", "motionevent", "DOWN", x, y)
        try:
            for _ in range(5):              # the row takes a moment to appear
                self.d.sleep(0.4)
                hit = next((n for n in self.read().nodes if n.desc == char or n.text == char), None)
                if hit:
                    break
            if hit:
                x, y = hit.center
                self.adb.shell("input", "motionevent", "MOVE", x, y)
        finally:                            # CANCEL lets go without typing anything
            self.adb.shell("input", "motionevent", "UP" if hit else "CANCEL", x, y)
            self.kb = None
        if not hit:
            raise CannotType(f"no key for {char!r}")

    def _letters_with(self, kb, char):
        if not kb.is_letters:
            kb = self._switch(kb.key("back_to_prime"), "letters")
        for _ in range(4):
            if char in kb.chars:
                return kb
            if char.swapcase() in kb.chars:
                kb = self._switch(kb.key("shift"), "shift")
                if char in kb.chars:
                    return kb
                raise GboardError("shift did not work")
            if kb.key("switch_to_next_language") is None:
                break
            kb = self._switch(kb.key("switch_to_next_language"), "next language")
        raise CannotType(f"no key for {char!r}")

    def _symbols_with(self, kb, char, leave_letters=False):
        if kb.is_letters and (leave_letters or char not in kb.chars):
            kb = self._switch(kb.key("switch_to_symbol"), "symbols")
        for _ in range(2):
            if char in kb.chars:
                return kb
            kb = self._switch(kb.key("shift"), "more symbols")
        raise CannotType(f"no key for {char!r}")

    # ---------- emoji ----------

    def _leave_panel(self, kb):
        kb = self._switch(kb.key("back_to_prime") or kb.top_row()[1], "letters")
        if not kb.is_letters:
            kb = self.read()
        return kb

    def _open_panel(self, kb):
        if not kb.is_letters:
            kb = self._switch(kb.key("back_to_prime"), "letters")
        comma = kb.chars.get(",")
        if comma is None:
            raise GboardError("Gboard's emoji key not found")
        self._hold(comma)
        kb = self.read()
        if not kb.is_emoji_panel:
            raise GboardError("Gboard's emoji panel did not open")
        return kb

    def delete(self, many=False):
        """Tap the delete key, or slide left from it, which deletes a few dozen characters."""
        kb = self.read()
        if kb.is_emoji_panel:
            kb = self._leave_panel(kb)
        node = kb.key("del")
        if node is None:
            raise GboardError("Gboard's delete key not found")
        if many:
            x, y = node.center
            self.adb.drag([(x, y), (x - 60, y)] + [(25 + (x - 60 - 25) * f, y) for f in (.8, .6, .4, .2, .01, 0)],
                          0.25)
        else:
            self._tap(node)
        self.kb = None

    def _type_emoji(self, emoji):
        want = plain(emoji)
        base = plain(TONES.sub("", emoji))
        if base not in INDEX:
            raise CannotType(f"Gboard has no {emoji}")
        kb = self.kb or self.read()
        if kb.is_emoji_panel and want not in kb.emoji():
            kb = self._leave_panel(kb)      # reopened, it starts at the top with the recent ones
        if not kb.is_emoji_panel:
            kb = self._open_panel(kb)
        cell = self._find(kb, want, base)
        shown = next(e for e, cells in self.kb.emoji().items() if cell in cells)
        if shown == want:
            self._tap(cell)
            return
        self._hold(cell)                    # skin tones
        before = cell.bounds
        choice = [n for n in self.read().emoji().get(want, []) if n.bounds != before]
        if not choice:
            self.d.touch.back()
            self.kb = None
            raise CannotType(f"Gboard does not offer {emoji}")
        self._tap(choice[-1])
        self.kb = None

    def _open_category(self, kb, number):
        """0 = recent ones, 1 = smileys ... 9 = flags (the last). On a freshly opened panel."""
        tabs, _ = kb.top_row()
        if number < len(tabs):
            return self._switch(tabs[number], "emoji category")
        for _ in range(2):                  # scroll the row to its end and count from there
            self.adb.swipe(*tabs[-1].center, *tabs[0].center, 250)
        tabs, _ = self.read().top_row()
        if CATEGORIES - number > len(tabs):
            raise GboardError("emoji category not reachable")
        return self._switch(tabs[number - CATEGORIES], "emoji category")

    def _find(self, kb, want, base):
        def visible(kb):
            cells = kb.emoji()
            for e in [want] + [e for e in cells if TONES.sub("", e) == base]:
                if e in cells:
                    return e, cells[e][0]
            return None

        def confirmed(kb):
            """Seen at the same place in two readings: nothing is moving under the finger."""
            hit = visible(kb)
            for _ in range(4):
                if not hit:
                    return None
                again = visible(self.read())
                if again and again[0] == hit[0] and again[1].bounds == hit[1].bounds:
                    return again[1]
                hit = again
            return None

        cell = confirmed(kb)                # e.g. among the recent ones
        if cell:
            return cell
        target = INDEX[base]
        starts = _PANEL["tab_starts"] + [_PANEL["flags_start"]]
        first = max(i for i, s in enumerate(starts) if s <= target)
        for tab in (first, first - 1):      # scrolling is only reliable downwards
            if tab < 0:
                break
            if tab != first:
                kb = self._open_panel(self._leave_panel(self.kb))
            kb = self._open_category(kb, tab + 1)
            seen = None
            for _ in range(20):
                cell = confirmed(kb)
                if cell:
                    return cell
                cells = kb.emoji()
                places = sorted(INDEX[e] for e in cells if e in INDEX)
                if not places or list(cells) == seen:
                    break
                last = places[len(places) * 9 // 10]    # not the very last: some are listed twice
                if places[len(places) // 2] > target + 60:
                    break                   # already past it: start one category earlier
                seen = list(cells)
                nodes = sorted((n for ns in cells.values() for n in ns), key=lambda n: n.top)
                x, low, high = nodes[-1].center[0], nodes[-1].center[1], nodes[0].center[1]
                far = target - last
                if far > 110:               # quick swipes, stopping well before it
                    for _ in range(min(4, far // 80)):
                        self.adb.swipe(x, low, x, high, 300)
                else:                       # slow and less than a page: skips nothing
                    self.adb.swipe(x, low, x, high + (low - high) // 4, 700)
                kb = self.read()
        raise CannotType(f"{want} not found in Gboard's emoji panel")
