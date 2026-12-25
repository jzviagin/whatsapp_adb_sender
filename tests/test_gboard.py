import unittest

from tests.test_flow import PKG, RESULT_ON_WA, SEARCHING, make_driver, make_phone, node, to_xml
from wa_sender.gboard import Keyboard, is_emoji
from wa_sender.whatsapp import SendError

K = "com.google.android.inputmethod.latin:id/"
LETTERS = "\u05e9\u05dc\u05d5\u05dd\u05d0\u05d1"


def key(char, i, y=1600):
    return node(rid=f"{K}D{i:02d}", desc=char, bounds=(i * 100, y, i * 100 + 100, y + 150))


def special(name, i, desc="", y=2000):
    return node(rid=f"{K}key_pos_{name}", desc=desc or name, bounds=(i * 100, y, i * 100 + 100, y + 150))


def language(i, y=2000):
    return node(desc="\u05e2\u05d1\u05e8\u05d9\u05ea", bounds=(i * 100 + 5, y, i * 100 + 95, y + 120))


class Gboard:
    """Attach a small Hebrew Gboard (letters, symbols, emoji panel) to the fake phone."""

    def __init__(self, phone, wrong=None, enter="Enter"):
        self.enter, self.sent_early = enter, False
        self.phone, self.page, self.wrong = phone, "letters", wrong or {}
        self.reader = phone.reader = self
        self.tap, self.swipe, self.stickers = phone.tap, phone.swipe, 0
        phone.keyboard_ui, phone.tap, phone.swipe = self.ui, self.on_tap, self.on_swipe

    def nodes(self):
        if self.page == "letters":
            return [key(c, i) for i, c in enumerate(LETTERS)] + [
                special("ime_action", 6, self.enter), key("-", 7),
                key(",", 1, 2000), special("switch_to_symbol", 0), special("space", 3), language(3)]
        if self.page == "symbols":      # labels of brackets are mirrored on a Hebrew keyboard
            return [key(c, i) for i, c in enumerate("0123456789")] + [
                key(c, i, 1800) for i, c in enumerate("+()!-")] + [
                special("back_to_prime", 0), special("space", 3), language(3), special("shift", 5)]
        if self.page == "held":
            return [node(desc="\u2013", bounds=(500, 1500, 600, 1600))]
        return [node(desc="Sticker of \U0001F389 with \U0001F600", bounds=(0, 1300, 180, 1480)),
                node(desc="Emoji \U0001F389", bounds=(0, 1600, 130, 1750)),
                node(desc="Emoji \U0001F600", bounds=(200, 1600, 330, 1750)),
                special("back_to_prime", 0)]

    def ui(self):
        return to_xml(self.nodes())

    def on_swipe(self, x1, y1, x2, y2, ms):
        if (x1, y1) == (x2, y2) and self.page == "letters":
            self.page = "emoji"

    def on_tap(self, x, y):
        hits = [n for n in self.nodes() if n["bounds"][0] <= x <= n["bounds"][2]
                and n["bounds"][1] <= y <= n["bounds"][3]]
        if y < 1290 or not hits or self.phone.state not in ("chat", "search", "results"):
            return self.tap(x, y)
        n = hits[0]
        name = n["rid"].split("key_pos_")[-1]
        if name in ("switch_to_symbol", "back_to_prime"):
            self.page = "symbols" if name == "switch_to_symbol" else "letters"
            return
        if n["desc"].startswith("Sticker"):
            self.stickers += 1
            return
        if name == "ime_action":
            if self.enter != "Enter":
                self.sent_early = True
            self.phone.entry_text += "\n"
            return
        c = " " if name == "space" else n["desc"].split()[-1]
        if self.page == "symbols":
            c = {"(": ")", ")": "("}.get(c, c)
        self.phone.shell("input", "text", self.wrong.get(c, c).replace(" ", "%s"))


    def motion(self, action, x, y):
        if action == "DOWN":
            on = [n for n in self.nodes() if n["desc"] == "-" and n["bounds"][0] <= x <= n["bounds"][2]
                  and n["bounds"][1] <= y <= n["bounds"][3]]
            self.page = "held" if on and self.page == "symbols" else self.page
        elif self.page == "held" and action in ("UP", "CANCEL"):
            self.page = "symbols"
            if action == "UP":
                self.phone.entry_text += "\u2013"


ADBKEYBOARD, GBOARD = "com.android.adbkeyboard/.AdbIME", "com.google.android.inputmethod.latin/.LatinIME"


def send(message, installed=("com.android.adbkeyboard",), results=RESULT_ON_WA, ime=GBOARD, closed=0, **kw):
    phone = make_phone(results, installed=set(installed))
    phone.reader = None
    gboard = Gboard(phone, **kw)
    d = make_driver(phone, text_input="gboard")
    phone.ime, phone.closed = ime, closed
    shell, ui = phone.shell, phone.keyboard_ui

    def fake_shell(*a):
        if a[:2] == ("settings", "get"):
            return phone.ime
        if a[:2] == ("ime", "list"):
            return f"{ADBKEYBOARD}\n{GBOARD}\n"
        if a[:2] == ("ime", "set"):
            phone.ime = a[2]
        return gboard.motion(*a[2:]) if a[:2] == ("input", "motionevent") else shell(*a)

    def keyboard_ui():
        if phone.state == "chat" and phone.closed:
            phone.closed -= 1
            return None
        return ui()

    phone.shell, phone.keyboard_ui = fake_shell, keyboard_ui
    try:
        code, body = d.send("+972501234567", message)
    except SendError as e:
        code, body = e.http_status, {"detail": e.detail, **e.extra}
    broadcasts = [a for a in phone.log if a[:3] == ("shell", "am", "broadcast")]
    return code, body, phone, gboard, broadcasts


class GboardTests(unittest.TestCase):
    def test_letters_symbols_brackets_and_emoji_are_tapped(self):
        text = "\u05e9\u05dc\u05d5\u05dd (12)! \U0001F389\U0001F600 \u05d0"
        code, body, phone, gboard, broadcasts = send(text)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"]), (200, [text], 0))
        self.assertEqual(broadcasts, [])
        self.assertEqual(gboard.stickers, 0)

    def test_new_line_is_tapped_only_on_an_enter_key(self):
        text = "\u05e9\u05dc\n\u05d5"
        code, _, phone, _, broadcasts = send(text)
        self.assertEqual((code, phone.sent, broadcasts), (200, [text], []))
        code, _, phone, gboard, broadcasts = send(text, enter="Send")
        self.assertEqual((code, phone.sent, len(broadcasts)), (200, [text], 1))
        self.assertFalse(gboard.sent_early)

    def test_held_character_uses_the_key_on_the_symbols_page(self):
        text = "\u05e9 \u2013 \u05dc"
        code, _, phone, _, broadcasts = send(text)
        self.assertEqual((code, phone.sent, broadcasts), (200, [text], []))

    def test_unknown_emoji_uses_adbkeyboard(self):
        text = "\u05e9\u05dc\n\u05d5 \U0001F468\u200d\U0001F469\u200d\U0001F467"
        code, _, phone, _, broadcasts = send(text)
        self.assertEqual((code, phone.sent, len(broadcasts)), (200, [text], 1))

    def test_phone_left_on_adbkeyboard_is_switched_to_gboard(self):
        text = "\u05e9\u05dc\u05d5\u05dd"
        code, body, phone, _, broadcasts = send(text, ime=ADBKEYBOARD)
        self.assertEqual((code, phone.sent, broadcasts, phone.ime), (200, [text], [], GBOARD))
        self.assertEqual(body["whatsapp_restarts"], 0)

    def test_box_is_tapped_again_if_no_keyboard_shows(self):
        text = "\u05e9\u05dc\u05d5\u05dd"
        code, body, phone, _, broadcasts = send(text, closed=1)
        self.assertEqual((code, phone.sent, broadcasts, body["whatsapp_restarts"]), (200, [text], [], 0))

    def test_keyboard_that_never_opens_is_an_error_not_adbkeyboard(self):
        code, _, phone, _, broadcasts = send("\u05e9\u05dc", closed=999)
        self.assertEqual((code, phone.sent, broadcasts), (500, [], []))

    def test_wrong_text_is_never_sent_or_typed_with_adbkeyboard(self):
        code, _, phone, _, broadcasts = send("\u05e9\u05dc\u05d5\u05dd", wrong={"\u05dc": "\u05d1"})
        self.assertEqual((code, phone.sent, broadcasts), (500, [], []))

    def test_gboard_is_still_used_after_a_restart_for_another_reason(self):
        no_results = SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name", text="No results found for '+97'",
                                       bounds=(200, 300, 800, 400))]
        text = "\u05e9\u05dc\u05d5\u05dd"
        code, body, phone, _, broadcasts = send(
            text, results=lambda p: RESULT_ON_WA if getattr(p, "force_stops", 0) else no_results)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"]), (200, [text], 1))
        self.assertEqual(broadcasts, [])

    def test_gboard_is_used_again_after_it_mistyped_the_number(self):
        def results(p):
            shown = "+972501234567" if getattr(p, "force_stops", 0) else "+97250123456"
            return [node(rid=f"{PKG}:id/search_src_text", text=shown, bounds=(100, 50, 900, 150)),
                    RESULT_ON_WA[-1]]
        text = "\u05e9\u05dc"
        code, body, phone, _, broadcasts = send(text, results=results)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"], len(broadcasts)), (200, [text], 1, 0))

    def test_letter_without_a_key_uses_adbkeyboard(self):
        code, _, phone, _, broadcasts = send("\u05e9\u0416")
        self.assertEqual((code, phone.sent, len(broadcasts)), (200, ["\u05e9\u0416"], 1))

    def test_suggestions_and_stickers_are_not_keys_or_emoji(self):
        kb = Keyboard(to_xml([key("a", 0), node(desc="A", bounds=(300, 1400, 400, 1500))]))
        self.assertEqual(list(kb.chars), ["a"])
        kb = Keyboard(to_xml([node(desc="Sticker of \U0001F389 with \U0001F600", bounds=(0, 0, 150, 150))]))
        self.assertEqual(kb.emoji(), {})

    def test_is_emoji(self):
        self.assertTrue(all(map(is_emoji, ["\U0001F389", "\u2764\ufe0f", "1\ufe0f\u20e3", "\U0001F1EE\U0001F1F1"])))
        self.assertFalse(any(map(is_emoji, ["a", "1", "\u05d0", "?", "\u05e9\u05c1", "\n"])))


if __name__ == "__main__":
    unittest.main()
