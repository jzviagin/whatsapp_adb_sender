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
        phone.drag, self.closes = self.on_drag, True
        launcher = dict(package="com.android.launcher")
        phone.screens["launcher"] = [node(text="WhatsApp, has 3 notifications", bounds=(800, 900, 1000, 1100), **launcher)]
        phone.screens["recents"] = lambda p: [node(text="Close all", bounds=(300, 2100, 700, 2200), **launcher)] + (
            [node(text="WhatsApp", bounds=(200, 300, 850, 1800), **launcher)] if p.running else [])
        phone.on_tap[("launcher", "WhatsApp, has 3 notifications")] = self.opened
        phone.running = True

    def nodes(self):
        if self.page == "letters":
            return [key(c, i) for i, c in enumerate(LETTERS)] + [
                special("ime_action", 6, self.enter), key("-", 7), special("del", 9),
                key(",", 1, 2000), special("switch_to_symbol", 0), special("space", 3), language(3)]
        if self.page == "symbols":      # labels of brackets are mirrored on a Hebrew keyboard
            return [key(c, i) for i, c in enumerate("0123456789")] + [
                key(c, i, 1800) for i, c in enumerate("+()!-")] + [
                special("back_to_prime", 0), special("space", 3), language(3), special("shift", 5), special("del", 9)]
        if self.page == "held":
            return [node(desc="\u2013", bounds=(500, 1500, 600, 1600))]
        return [node(desc="Sticker of \U0001F389 with \U0001F600", bounds=(0, 1300, 180, 1480)),
                node(desc="Emoji \U0001F389", bounds=(0, 1600, 130, 1750)),
                node(desc="Emoji \U0001F600", bounds=(200, 1600, 330, 1750)),
                special("back_to_prime", 0)]

    def ui(self):
        return to_xml(self.nodes())

    def opened(self, phone):
        phone.state, phone.running = "home", True

    def on_drag(self, points, hold=0):
        self.phone.log.append(("drag", points[0], points[-1]))
        if points[0][1] > 2390:
            self.phone.state = "recents"
        elif self.page in ("letters", "symbols") and 900 <= points[0][0] <= 1000:
            self.phone.entry_text = self.phone.entry_text[:-40]

    def on_swipe(self, x1, y1, x2, y2, ms):
        if x1 < 5:
            self.phone.log.append(("back",))
            self.phone.state = self.phone.on_back.get(self.phone.state, self.phone.state)
            return
        if y1 > 2390:
            self.phone.log.append(("home",))
            self.phone.state = "launcher"
            return
        if self.phone.state == "recents":
            if self.closes:
                self.phone.running = False
                self.phone.closed_times = getattr(self.phone, "closed_times", 0) + 1
            return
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
        if name == "del":
            self.deleted = True
            self.phone.entry_text = self.phone.entry_text[:-1]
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


def send(message, installed=("com.android.adbkeyboard",), results=RESULT_ON_WA, ime=GBOARD, closed=0,
         navigation="2", draft="", closes=True, label="WhatsApp", **kw):
    phone = make_phone(results, installed=set(installed))
    phone.reader = None
    gboard = Gboard(phone, **kw)
    d = make_driver(phone, text_input="gboard", whatsapp_label=label)
    phone.ime, phone.closed, phone.entry_text, gboard.closes = ime, closed, draft, closes
    shell, ui = phone.shell, phone.keyboard_ui

    def fake_shell(*a):
        if a == ("settings", "get", "secure", "navigation_mode"):
            return navigation
        if a == ("wm", "size"):
            return "Physical size: 1080x2400"
        if a == ("dumpsys", "power"):
            return "mWakefulness=Awake"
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


def not_touches(phone):
    return [e for e in phone.log if e[0] == "key" or e[:2] in (("shell", "am"), ("shell", "monkey"))
            or e[:3] == ("shell", "input", "keyevent")]


class TouchTests(unittest.TestCase):
    TEXT = "\u05e9\u05dc\u05d5\u05dd"

    def test_whole_send_uses_only_touches(self):
        code, _, phone, _, _ = send(self.TEXT)
        self.assertEqual((code, phone.sent, not_touches(phone)), (200, [self.TEXT], []))
        self.assertIn(("back",), phone.log)

    def test_leftover_draft_is_deleted_with_gboards_delete_key(self):
        code, body, phone, _, _ = send(self.TEXT, draft="\u05d0" * 95)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"], not_touches(phone)), (200, [self.TEXT], 0, []))

    def test_whatsapp_is_restarted_by_swiping_it_away_and_tapping_its_icon(self):
        def results(p):
            return RESULT_ON_WA if getattr(p, "closed_times", 0) else [
                node(rid=f"{PKG}:id/search_src_text", text="+97250123456", bounds=(100, 50, 900, 150)), RESULT_ON_WA[-1]]
        code, body, phone, _, _ = send(self.TEXT, results=results)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"], phone.closed_times), (200, [self.TEXT], 1, 1))
        self.assertEqual(not_touches(phone), [])

    def test_last_digit_is_deleted_with_gboards_delete_key(self):
        no_results = SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name", text="No results found for '+97'",
                                       bounds=(200, 300, 800, 400))]
        code, body, phone, _, _ = send(
            self.TEXT, results=lambda p: RESULT_ON_WA if getattr(p.reader, "deleted", False) else no_results)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"], not_touches(phone)), (200, [self.TEXT], 0, []))

    def test_force_stop_only_if_swiping_away_fails(self):
        wrong = [node(rid=f"{PKG}:id/search_src_text", text="+97250123456", bounds=(100, 50, 900, 150)), RESULT_ON_WA[-1]]
        code, _, phone, _, _ = send(self.TEXT, closes=False,
                                    results=lambda p: RESULT_ON_WA if getattr(p, "force_stops", 0) else wrong)
        self.assertEqual((code, phone.sent, phone.force_stops), (200, [self.TEXT], 1))

    def test_no_icon_is_a_clear_error(self):
        phone_error = send(self.TEXT, label="Other")
        self.assertEqual(phone_error[0], 503)
        self.assertIn("icon", phone_error[1]["detail"])


class PaceTests(unittest.TestCase):
    def test_longer_wait_after_words_and_sentences(self):
        d = make_driver(make_phone(RESULT_ON_WA))
        letter, word, sentence = (d._key_gap(c) for c in ("a", " ", "."))
        self.assertLess(letter, word)
        self.assertLess(word, sentence)
        d.uniform = lambda a, b: a          # the chance is drawn too: now a thinking pause
        self.assertGreater(d._key_gap(" "), 0.6)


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
            text, results=lambda p: RESULT_ON_WA if getattr(p, "closed_times", 0) else no_results)
        self.assertEqual((code, phone.sent, body["whatsapp_restarts"]), (200, [text], 1))
        self.assertEqual(broadcasts, [])

    def test_gboard_is_used_again_after_it_mistyped_the_number(self):
        def results(p):
            shown = "+972501234567" if getattr(p, "closed_times", 0) else "+97250123456"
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
