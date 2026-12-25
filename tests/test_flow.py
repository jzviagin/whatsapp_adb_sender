import datetime as dt
import unittest
from xml.sax.saxutils import quoteattr

from wa_sender.config import load_config
from wa_sender.dates import parse_divider
from wa_sender.whatsapp import SendError, WhatsAppDriver, normalize_number, split_characters

PKG = "com.whatsapp"
TODAY = dt.date(2026, 12, 1)   # a Tuesday


def node(rid="", text="", desc="", bounds=(0, 0, 100, 100), package=PKG):
    return dict(rid=rid, text=text, desc=desc, bounds=bounds, package=package)


def to_xml(nodes):
    parts = ['<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="0">',
             f'<node resource-id="" text="" content-desc="" class="android.widget.FrameLayout" '
             'package="android" bounds="[0,0][1080,2400]">']
    for n in nodes:
        x1, y1, x2, y2 = n["bounds"]
        parts.append(f'<node resource-id={quoteattr(n["rid"])} text={quoteattr(n["text"])} '
                     f'content-desc={quoteattr(n["desc"])} class="android.view.View" '
                     f'package={quoteattr(n["package"])} bounds="[{x1},{y1}][{x2},{y2}]"/>')
    parts.append("</node></hierarchy>")
    return "".join(parts)


class FakePhone:
    """A tiny state machine pretending to be WhatsApp."""

    def __init__(self, screens, start="launcher", on_tap=None, on_text=None, on_back=None,
                 installed=()):
        self.screens = screens          # state -> list of nodes (or callable returning list)
        self.state = start
        self.on_tap = on_tap or {}      # (state, rid or text or desc) -> new state
        self.on_text = on_text or {}    # state -> new state
        self.on_back = on_back or {}
        self.installed = set(installed)
        self.entry_text = ""
        self.sent = []
        self.log = []

    def _nodes(self):
        nodes = self.screens[self.state]
        return nodes(self) if callable(nodes) else nodes

    def dump_ui(self):
        return to_xml(self._nodes())

    def tap(self, x, y):
        self.log.append(("tap", x, y))
        for n in self._nodes():
            x1, y1, x2, y2 = n["bounds"]
            if x1 <= x <= x2 and y1 <= y <= y2:
                for key in (n["rid"], n["text"], n["desc"]):
                    if key and (self.state, key) in self.on_tap:
                        target = self.on_tap[(self.state, key)]
                        if callable(target):
                            target(self)
                        else:
                            self.state = target
                        return
        # tap on nothing interesting: no change

    def quick_tap(self, x, y, hold_ms=50):
        self.tap(x, y)

    def swipe(self, *a):
        self.log.append(("swipe",) + a)
        if callable(self.on_tap.get((self.state, "swipe"))):
            self.on_tap[(self.state, "swipe")](self)
        elif (self.state, "swipe") in self.on_tap:
            self.state = self.on_tap[(self.state, "swipe")]

    def keyevent(self, *keys):
        self.log.append(("key",) + keys)
        if "KEYCODE_BACK" in keys and self.state in self.on_back:
            self.state = self.on_back[self.state]
        if "KEYCODE_DEL" in keys:
            self.entry_text = ""

    def screenshot(self):
        return b"\x89PNG fake"

    def is_package_installed(self, pkg):
        return pkg in self.installed

    def shell(self, *args):
        self.log.append(("shell",) + args)
        if args[:2] == ("monkey", "-p") or args[:3] == ("am", "start", "-n"):
            self.state = "home"
        elif args[:3] == ("cmd", "package", "resolve-activity"):
            return "priority=0 preferredOrder=0 match=0x108000\ncom.whatsapp/.Main\n"
        elif args[:2] == ("am", "force-stop"):
            self.state = "launcher"
            self.force_stops = getattr(self, "force_stops", 0) + 1
        elif args[:2] == ("input", "text"):
            text = args[2].replace("%s", " ")
            if self.state == "chat" or self.state.startswith("chat"):
                self.entry_text += text
            elif self.state in self.on_text:
                self.state = self.on_text[self.state]
        elif args[:2] == ("settings", "get"):
            return "com.google.android.inputmethod.latin/.LatinIME\n"
        elif args[:3] == ("am", "broadcast", "-a"):
            import base64
            self.entry_text += base64.b64decode(args[6]).decode()
        return ""


HOME = [node(desc="New chat", bounds=(900, 2100, 1050, 2250)),
        node(text="Chats", bounds=(0, 2300, 270, 2400))]
NEW_CHAT = [node(desc="Search", bounds=(900, 50, 1000, 150))]
SEARCHING = [node(rid=f"{PKG}:id/search_src_text", bounds=(100, 50, 900, 150))]
RESULT_ON_WA = SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name", text="Dana",
                                 bounds=(200, 300, 800, 400))]
RESULT_INVITE = SEARCHING + [
    node(text="Invite to WhatsApp", bounds=(0, 250, 1080, 290)),
    node(rid=f"{PKG}:id/contactpicker_row_name", text="Moshe", bounds=(200, 300, 800, 400)),
    node(text="Invite", bounds=(850, 300, 1050, 400))]
RESULT_NONE = SEARCHING + [node(text="No results found for '+972'", bounds=(0, 300, 1080, 400))]


def chat_screen(extra):
    def build(phone):
        return extra + [
            node(rid=f"{PKG}:id/entry", text=phone.entry_text or "Message", bounds=(50, 2200, 850, 2300)),
            node(rid=f"{PKG}:id/send", desc="Send", bounds=(900, 2200, 1050, 2300))]
    return build


def do_send(phone):
    phone.sent.append(phone.entry_text)
    phone.entry_text = ""


def make_phone(result_screen, chat_extra=(), **kw):
    screens = {
        "launcher": [node(text="Clock", package="com.android.launcher")],
        "home": HOME, "new_chat": NEW_CHAT, "search": SEARCHING, "results": result_screen,
        "chat": chat_screen(list(chat_extra)),
    }
    screens.update(kw.pop("screens", {}))
    on_tap = {("home", "New chat"): "new_chat", ("new_chat", "Search"): "search",
              ("results", "Dana"): "chat", ("chat", f"{PKG}:id/send"): do_send}
    on_tap.update(kw.pop("on_tap", {}))
    return FakePhone(screens, on_tap=on_tap, on_text={"search": "results"},
                     on_back={"chat": "results", "results": "new_chat", "new_chat": "home"}, **kw)


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def monotonic(self):
        return self.t


def make_driver(phone, **cfg_over):
    cfg = load_config()
    cfg["debug_dir"] = None
    cfg.update(cfg_over)
    clock = FakeClock()
    pauses = []

    def uniform(a, b):
        pauses.append((a, b))
        return (a + b) / 2

    d = WhatsAppDriver(phone, cfg, sleep=clock.sleep, monotonic=clock.monotonic,
                       uniform=uniform, today=lambda: TODAY)
    d.pauses = pauses
    return d


def bubble(y):
    return node(rid=f"{PKG}:id/date", text="10:15", bounds=(800, y, 900, y + 30))


def divider(text, y):
    return node(rid=f"{PKG}:id/conversation_row_date_divider", text=text, bounds=(400, y, 680, y + 40))


class SendFlowTests(unittest.TestCase):
    def test_sends_message(self):
        phone = make_phone(RESULT_ON_WA)
        d = make_driver(phone)
        code, body = d.send("+972 50-123-4567", "Hello there")
        self.assertEqual((code, body["status"], body["contact_name"]), (200, "sent", "Dana"))
        self.assertEqual(phone.sent, ["Hello there"])
        # number and message are typed one character at a time
        typed = [e[3] for e in phone.log if e[:3] == ("shell", "input", "text")]
        self.assertEqual(typed, list("+972501234567") + list("Hello") + ["%s"] + list("there"))
        # every interaction was preceded by a random 0.3-0.8s pause, and there is a very
        # short one between characters (none before the first of each text)
        self.assertEqual(set(d.pauses) - {(0.05, 0.3), (0, 1), (0.2, 0.7)}, {(0.3, 0.8), (0.03, 0.15), (0.2, 0.6)})
        self.assertEqual(d.pauses.count((0.03, 0.15)), 12 + 10)

    def test_screen_reading_time_counts_towards_the_pause(self):
        d = make_driver(make_phone(RESULT_ON_WA))
        slept = []
        now = {"t": 100.0}
        d.sleep, d.monotonic = slept.append, lambda: now["t"]
        d.back()                        # first interaction: the full pause (0.55 here)
        now["t"] += 0.2
        d.back()                        # 0.2 s already passed
        now["t"] += 2.8                 # a screen read
        d.back()                        # nothing left to wait
        self.assertEqual([round(x, 2) for x in slept], [0.55, 0.35])

    def test_clear_result_is_tapped_after_one_read(self):
        def reads_until_chat(field_text):
            box = node(rid=f"{PKG}:id/search_src_text", text=field_text, bounds=(100, 50, 900, 150))
            reads = []

            def results(phone):
                reads.append(1)
                return [box, RESULT_ON_WA[-1]]
            phone = make_phone(results)
            self.assertEqual(make_driver(phone).send("+972501234567", "Hi")[0], 200)
            return len(reads) - 1       # the fake phone also looks at the screen on the tap
        clear, unclear = reads_until_chat("+972 50-123-4567"), reads_until_chat("")
        self.assertEqual(unclear - clear, 1)

    def test_invite_only_result_is_given_time_before_404(self):
        # WhatsApp lists the number under Invite first, then finds it online
        clock = {}

        def results(phone):
            return RESULT_ON_WA if clock["d"].monotonic() - clock["d"].last_action > 3 else RESULT_INVITE
        phone = make_phone(results)
        clock["d"] = make_driver(phone)
        code, body = clock["d"].send("+972501234567", "Hi")
        self.assertEqual((code, body["contact_name"], body["whatsapp_restarts"]), (200, "Dana", 0))

    def test_messages_that_load_late_still_count_as_a_conversation(self):
        reads = {"n": 0}

        def chat(phone):
            reads["n"] += 1
            late = [divider("Yesterday", 1500), bubble(1600)] if reads["n"] > 1 else []
            return chat_screen(late)(phone)
        phone = make_phone(RESULT_ON_WA, screens={"chat": chat})
        code, _ = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual(code, 409)
        self.assertEqual(phone.sent, [])

    def test_no_results_is_searched_again_by_retyping_the_last_digit(self):
        no_results = SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name", text="No results found for '+97'",
                                       bounds=(200, 300, 800, 400))]
        phone = make_phone(lambda p: RESULT_ON_WA if ("key", "KEYCODE_DEL") in p.log else no_results)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["contact_name"], body["whatsapp_restarts"]), (200, "Dana", 0))
        self.assertEqual(phone.sent, ["Hi"])

    def test_hebrew_message_missing_a_letter_is_never_sent(self):
        phone = make_phone(RESULT_ON_WA, installed={"com.android.adbkeyboard"})
        orig, lost = phone.shell, []

        def shell(*args):
            if args[:2] == ("am", "broadcast") and not phone.entry_text and not lost:
                lost.append(args)       # the first letter gets lost, the first time
                return ""
            return orig(*args)
        phone.shell = shell
        code, body = make_driver(phone).send("+972501234567", "שלום 👋\nמה נשמע")
        self.assertEqual((code, body["whatsapp_restarts"]), (200, 1))
        self.assertEqual(phone.sent, ["שלום 👋\nמה נשמע"])

    def test_screen_is_kept_on_during_long_adbkeyboard_typing(self):
        # broadcasts don't restart the phone's screen timeout; with the screen off they get lost
        phone = make_phone(RESULT_ON_WA, installed={"com.android.adbkeyboard"})
        text = "\u05e9\u05dc" * 150                       # 300 characters, 27 s of pauses
        self.assertEqual(make_driver(phone).send("+972501234567", text)[0], 200)
        self.assertEqual(phone.sent, [text])
        presses = phone.log.count(("key", "KEYCODE_SHIFT_LEFT"))
        self.assertGreaterEqual(presses, 5)
        self.assertLess(presses, 10)

    def test_mistyped_number_is_never_used(self):
        # the box lost the last digit: the listed contact may be someone else
        screen = [node(rid=f"{PKG}:id/search_src_text", text="+97250123456", bounds=(100, 50, 900, 150)),
                  RESULT_ON_WA[-1]]
        phone = make_phone(screen)
        with self.assertRaises(SendError) as cm:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(cm.exception.extra["reason"], "number_mistyped")
        self.assertEqual(phone.sent, [])
        self.assertEqual(phone.entry_text, "")

    def test_results_of_a_partly_typed_number_are_not_used(self):
        # the first read still lists a contact matching only the first digits
        reads = {"n": 0}

        def results(phone):
            reads["n"] += 1
            if reads["n"] == 1:
                return SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name", text="Avi",
                                         bounds=(200, 300, 800, 400))]
            return RESULT_ON_WA
        phone = make_phone(results)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["contact_name"], body["whatsapp_restarts"]), (200, "Dana", 0))

    def test_split_characters_keeps_emoji_and_accents_whole(self):
        parts = ["a", "ש\u05c1", "👋🏽", "👨\u200d👩\u200d👧", "🇮🇱", "🇫🇷", "❤\ufe0f", "1\ufe0f\u20e3", "\n", "b"]
        self.assertEqual(split_characters("".join(parts)), parts)
        self.assertEqual(split_characters(""), [])

    def test_leaves_chat_after_sending(self):
        phone = make_phone(RESULT_ON_WA)
        code, _ = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(code, 200)
        self.assertNotEqual(phone.state, "chat")

    def test_leaves_chat_after_skipping(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[divider("Yesterday", 1500), bubble(1600)])
        code, _ = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual(code, 409)
        self.assertNotEqual(phone.state, "chat")

    def test_not_on_whatsapp_invite_section(self):
        phone = make_phone(RESULT_INVITE)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"]), (404, "not_on_whatsapp"))
        self.assertEqual(phone.sent, [])

    def test_not_on_whatsapp_no_results(self):
        phone = make_phone(RESULT_NONE)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"]), (404, "not_on_whatsapp"))

    def test_no_internet_during_search_is_503_not_404(self):
        # 2026-12-10: WhatsApp showed "No internet connection ... Try Again" instead of results,
        # and that was reported as not on WhatsApp
        screen = SEARCHING + [
            node(rid=f"{PKG}:id/error_contact_search_line1", text="No internet connection", bounds=(0, 300, 1080, 360)),
            node(rid=f"{PKG}:id/error_contact_search_line2", text="Make sure your phone is connected to the internet.",
                 bounds=(0, 370, 1080, 430)),
            node(rid=f"{PKG}:id/retry_button", text="Try Again", bounds=(400, 450, 680, 520))]
        phone = make_phone(screen)
        d = make_driver(phone)
        with self.assertRaises(SendError) as cm:
            d.send("+972501234567", "Hi")
        e = cm.exception
        self.assertEqual((e.http_status, e.status, e.extra.get("reason")), (503, "device_unavailable", "search_failed"))
        self.assertIn("No internet connection", e.detail)
        self.assertEqual(phone.sent, [])
        self.assertNotIn(("tap", 540, 485), phone.log)     # Try Again isn't tapped
        self.assertEqual(e.extra["whatsapp_restarts"], 0)  # not retried: it would fail the same way

    def test_something_went_wrong_during_search_is_503(self):
        screen = SEARCHING + [
            node(rid=f"{PKG}:id/error_contact_search_line1", text="Something went wrong", bounds=(0, 300, 1080, 360)),
            node(rid=f"{PKG}:id/retry_button", text="Try Again", bounds=(400, 450, 680, 520))]
        with self.assertRaises(SendError) as cm:
            make_driver(make_phone(screen)).send("+972501234567", "Hi")
        self.assertEqual(cm.exception.http_status, 503)
        self.assertIn("Something went wrong", cm.exception.detail)

    def test_skip_recent_conversation(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[divider("Yesterday", 1500), bubble(1600)])
        code, body = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual(code, 409)
        self.assertEqual(body["last_message_date"], "2026-11-30")
        self.assertEqual(body["days_ago"], 1)
        self.assertEqual(phone.sent, [])
        self.assertEqual(phone.entry_text, "")       # nothing typed, no draft

    def test_old_conversation_is_sent(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[divider("1 October 2026", 300), bubble(400),
                                                     divider("November 20, 2026", 1500), bubble(1600)])
        code, body = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual((code, body["status"]), (200, "sent"))

    def test_empty_chat_is_sent(self):
        phone = make_phone(RESULT_ON_WA)
        code, _ = make_driver(phone).send("+972501234567", "Hi", 30)
        self.assertEqual(code, 200)

    def test_scrolls_up_to_find_divider(self):
        phone = make_phone(
            RESULT_ON_WA, chat_extra=[bubble(500), bubble(900)],
            screens={"chat_up": chat_screen([divider("Today", 700), bubble(800)])},
            on_tap={("chat", "swipe"): "chat_up"})
        code, body = make_driver(phone).send("+972501234567", "Hi", 3)
        self.assertEqual((code, body["days_ago"]), (409, 0))
        self.assertTrue(any(e[0] == "swipe" for e in phone.log))

    def test_unreadable_divider_is_error_not_guess(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[divider("Hier", 1500), bubble(1600)])
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual(ctx.exception.http_status, 500)
        self.assertEqual(phone.sent, [])

    def test_locked_phone(self):
        phone = make_phone(RESULT_ON_WA, screens={"launcher": [
            node(rid="com.android.systemui:id/keyguard_root_view", package="com.android.systemui")]})
        phone.shell = lambda *a: ""        # launching does nothing while locked
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.status, "device_unavailable")

    def test_unicode_needs_adbkeyboard(self):
        phone = make_phone(RESULT_ON_WA)
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "שלום")
        self.assertEqual(ctx.exception.http_status, 400)
        self.assertEqual(phone.log, [])          # failed before touching the phone

    def test_unicode_with_adbkeyboard(self):
        phone = make_phone(RESULT_ON_WA, installed={"com.android.adbkeyboard"})
        code, _ = make_driver(phone).send("+972501234567", "שלום 👋\nline 2")
        self.assertEqual(code, 200)
        self.assertEqual(phone.sent, ["שלום 👋\nline 2"])
        self.assertEqual(sum(e[:3] == ("shell", "am", "broadcast") for e in phone.log), 13)
        # the keyboard is switched once, not per character
        self.assertEqual(sum(e[:3] == ("shell", "ime", "set") for e in phone.log), 2)
        self.assertIn(("shell", "ime", "set", "com.google.android.inputmethod.latin/.LatinIME"), phone.log)

    def test_bad_inputs(self):
        d = make_driver(make_phone(RESULT_ON_WA))
        for args in [("abc", "Hi"), ("+972501234567", ""), ("+972501234567", "Hi", -1),
                     ("+972501234567", "Hi", "x")]:
            with self.assertRaises(SendError) as ctx:
                d.send(*args)
            self.assertEqual(ctx.exception.http_status, 400)


class ScrollAndDebugTests(unittest.TestCase):
    def test_header_found_by_text_when_id_differs(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[
            node(rid=f"{PKG}:id/some_new_id", text="Yesterday", bounds=(400, 1500, 680, 1540)),
            node(rid=f"{PKG}:id/message_text", text="Monday", bounds=(50, 1600, 300, 1650)),
            bubble(1660)])
        code, body = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual((code, body["days_ago"]), (409, 1))
        self.assertFalse(any(e[0] == "swipe" for e in phone.log))

    def test_message_text_is_not_a_header(self):
        # A message saying "Monday" (left-aligned, message_text) must not count as a date.
        phone = make_phone(RESULT_ON_WA, chat_extra=[
            node(rid=f"{PKG}:id/message_text", text="Monday", bounds=(400, 1600, 680, 1650)),
            bubble(1660)])
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual(ctx.exception.extra["reason"], "last_message_date_not_found")

    def test_stops_when_scrolling_changes_nothing(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[bubble(500)])
        with self.assertRaises(SendError) as ctx:
            make_driver(phone, whatsapp_restarts=0).send("+972501234567", "Hi", 7)
        self.assertEqual(ctx.exception.http_status, 500)
        self.assertEqual(ctx.exception.extra["reason"], "last_message_date_not_found")
        self.assertEqual(sum(e[0] == "swipe" for e in phone.log), 1)
        self.assertEqual(phone.sent, [])

    def test_scroll_limit(self):
        counter = {"n": 0}

        def scroll(p):
            counter["n"] += 1          # every scroll shows different messages, never a header
        phone = make_phone(RESULT_ON_WA, chat_extra=[], on_tap={("chat", "swipe"): scroll},
                           screens={"chat": lambda p: chat_screen([bubble(500 + counter["n"])])(p)})
        with self.assertRaises(SendError):
            make_driver(phone, max_scrolls=3, whatsapp_restarts=0).send("+972501234567", "Hi", 7)
        self.assertEqual(counter["n"], 3)

    def test_keeps_scrolling_until_header(self):
        counter = {"n": 0}

        def scroll(p):
            counter["n"] += 1

        def chat(p):
            extra = [bubble(500 + counter["n"])]
            if counter["n"] >= 12:             # header only appears after 12 scrolls
                extra.append(divider("Saturday", 300))
            return chat_screen(extra)(p)
        phone = make_phone(RESULT_ON_WA, on_tap={("chat", "swipe"): scroll}, screens={"chat": chat})
        code, body = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual((code, body["last_message_date"]), (409, "2026-11-28"))
        self.assertEqual(counter["n"], 12)
        swipes = [e for e in phone.log if e[0] == "swipe"]
        self.assertTrue(all(e[-1] == 1000 for e in swipes))          # slow swipes
        self.assertTrue(all(e[4] - e[2] < 2400 * 0.5 for e in swipes))  # < half a screen each

    def test_debug_files_saved_on_failure(self):
        import os
        import tempfile
        phone = make_phone(RESULT_ON_WA, chat_extra=[bubble(500)])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SendError):
                make_driver(phone, debug_dir=tmp, whatsapp_restarts=0).send("+972501234567", "Hi", 7)
            files = sorted(os.listdir(tmp))
        self.assertEqual(len(files), 2)
        self.assertTrue(files[0].endswith("_last_message_date_not_found.png"))
        self.assertTrue(files[1].endswith("_last_message_date_not_found.xml"))

    def test_logs_steps(self):
        phone = make_phone(RESULT_ON_WA, chat_extra=[divider("Yesterday", 1500), bubble(1600)])
        with self.assertLogs("wa_sender", "INFO") as logs:
            make_driver(phone).send("+972501234567", "Hi", 7)
        text = "\n".join(logs.output)
        self.assertIn("date headers on screen: ['Yesterday']", text)
        self.assertIn("result: skipped", text)


    def test_today_header_above_business_notice_is_not_a_conversation(self):
        # 054-6060140: no messages, only WhatsApp's notice under a "Today" header
        phone = make_phone(RESULT_ON_WA, chat_extra=[
            divider("Today", 300),
            node(text="This business uses a secure service from Meta to manage this chat.",
                 bounds=(100, 360, 980, 500))])
        code, body = make_driver(phone).send("+972546060140", "Hi", 30)
        self.assertEqual((code, body["status"]), (200, "sent"))
        self.assertEqual(phone.sent, ["Hi"])

    def test_today_header_above_encryption_notice_after_old_messages(self):
        # old messages, then a "Today" header with only a notice under it
        phone = make_phone(RESULT_ON_WA, chat_extra=[
            divider("1 October 2026", 300), bubble(400),
            divider("Today", 1500),
            node(text="Messages and calls are end-to-end encrypted.", bounds=(100, 1560, 980, 1700))])
        code, body = make_driver(phone).send("+972501234567", "Hi", 30)
        self.assertEqual((code, body["status"]), (200, "sent"))

    def test_notice_header_ignored_after_scrolling(self):
        # newest message has no header above it on screen; the notice's "Today" header
        # stays visible after scrolling and must not be taken
        phone = make_phone(
            RESULT_ON_WA, chat_extra=[bubble(300), divider("Today", 1500)],
            screens={"chat_up": chat_screen([divider("3 November 2026", 200), bubble(400),
                                             bubble(1200), divider("Today", 1900)])},
            on_tap={("chat", "swipe"): "chat_up", ("chat_up", f"{PKG}:id/send"): do_send})
        code, body = make_driver(phone).send("+972501234567", "Hi", 7)
        self.assertEqual((code, body["status"]), (200, "sent"))
        self.assertTrue(any(e[0] == "swipe" for e in phone.log))


ACTION_ROWS = [node(rid=f"{PKG}:id/contactpicker_row_name", text="Share invite link", bounds=(200, 900, 800, 980)),
               node(rid=f"{PKG}:id/contactpicker_row_name", text="Contacts help", bounds=(200, 1000, 800, 1080))]


class SearchResultTests(unittest.TestCase):
    def test_number_with_invite_button_is_not_on_whatsapp_despite_action_rows(self):
        result = SEARCHING + [
            node(rid=f"{PKG}:id/contactpicker_row_name", text="+972 53-754-9306", bounds=(200, 300, 800, 400)),
            node(text="Invite", bounds=(850, 300, 1050, 400))] + ACTION_ROWS
        phone = make_phone(result, on_tap={("results", "Share invite link"): "share_sheet"},
                           screens={"share_sheet": [node(text="Messages", package="android")]})
        code, body = make_driver(phone).send("+972537549306", "Hi")
        self.assertEqual((code, body["status"]), (404, "not_on_whatsapp"))
        self.assertEqual(getattr(phone, "force_stops", 0), 0)
        self.assertNotEqual(phone.state, "share_sheet")

    def test_contact_chosen_not_action_row(self):
        phone = make_phone(RESULT_ON_WA + ACTION_ROWS)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["contact_name"]), (200, "Dana"))

    def test_foreign_screen_is_closed_before_launching(self):
        phone = make_phone(RESULT_ON_WA, screens={"launcher": [node(text="Messages", package="android")]})
        code, _ = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(code, 200)
        keys = [e[1] for e in phone.log if e[0] == "key"]
        self.assertIn("KEYCODE_HOME", keys)


    def test_whatsapp_closed_during_search_is_not_404(self):
        closed = {"n": 0}

        def typed_then_closed(p):
            # the first time, WhatsApp disappears right after the number is typed
            if closed["n"] == 0:
                closed["n"] += 1
                p.state = "launcher"
            else:
                p.state = "results"
        phone = make_phone(RESULT_ON_WA)
        phone.on_text = {"search": typed_then_closed}
        orig = phone.shell

        def shell(*args):
            if args[:2] == ("input", "text") and phone.state == "search":
                phone.on_text["search"](phone)
                return ""
            return orig(*args)
        phone.shell = shell
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"], body["whatsapp_restarts"]), (200, "sent", 1))

    def test_recents_screen_is_left_with_home(self):
        phone = make_phone(RESULT_ON_WA, screens={"launcher": [
            node(rid="com.oplus.launcher:id/oplus_task_header_title", text="Mobile network",
                 package="com.oplus.launcher"),
            node(rid="com.oplus.launcher:id/btn_clear", text="Close all", package="com.oplus.launcher")]})
        code, _ = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(code, 200)
        keys = [e[1] for e in phone.log if e[0] == "key"]
        self.assertIn("KEYCODE_HOME", keys)
        self.assertIn(("shell", "am", "start", "-n", "com.whatsapp/.Main"), phone.log)

    def test_missing_element_is_a_ui_error_not_a_crash(self):
        # the Chats screen without the New chat button
        phone = make_phone(RESULT_ON_WA, screens={"home": [node(text="Chats", bounds=(0, 2300, 270, 2400))]},
                           on_tap={("home", "Chats"): "home"})
        d = make_driver(phone, whatsapp_restarts=0)
        d.go_home = d.screen
        with self.assertRaises(SendError) as ctx:
            d.send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.extra["reason"], "element_missing")


class ChatPromptTests(unittest.TestCase):
    def test_trust_prompt_and_disappearing_notice_are_accepted(self):
        trust = [node(text="Do you trust this person?", bounds=(0, 1200, 1080, 1300)),
                 node(rid=f"{PKG}:id/primary_button", text="Continue to chat", bounds=(50, 2000, 1030, 2100)),
                 node(rid=f"{PKG}:id/secondary_button", text="Cancel chat", bounds=(50, 2150, 1030, 2250))]
        ephemeral = [node(text="Disappearing messages are on in this chat", bounds=(0, 1200, 1080, 1300)),
                     node(rid=f"{PKG}:id/ephemeral_nux_ok", text="OK", bounds=(50, 2000, 1030, 2100))]
        phone = make_phone(RESULT_ON_WA, screens={"trust": trust, "ephemeral": ephemeral},
                           on_tap={("results", "Dana"): "trust",
                                   ("trust", "Continue to chat"): "ephemeral",
                                   ("ephemeral", f"{PKG}:id/ephemeral_nux_ok"): "chat"})
        code, body = make_driver(phone).send("+972501234567", "Hi", 30)
        self.assertEqual((code, body["status"], body["whatsapp_restarts"]), (200, "sent", 0))
        self.assertEqual(phone.sent, ["Hi"])


class NoResultsTests(unittest.TestCase):
    NO_RESULTS = SEARCHING + [node(rid=f"{PKG}:id/contactpicker_row_name",
                                   text="No results found for '+972501234567'",
                                   bounds=(200, 300, 800, 400))] + ACTION_ROWS

    def test_transient_no_results_is_not_tapped_and_search_is_redone(self):
        # first search sticks on "No results found"; after a restart the contact shows up
        searches = {"n": 0}

        def typed(p):
            searches["n"] += 1
            p.state = "no_results" if searches["n"] == 1 else "results"
        phone = make_phone(RESULT_ON_WA, screens={"no_results": self.NO_RESULTS},
                           on_tap={("no_results", "No results found for '+972501234567'"): "broken"})
        phone.on_text = {"search": typed}
        orig = phone.shell

        def shell(*args):
            if args[:2] == ("input", "text") and phone.state == "search":
                typed(phone)
                return ""
            return orig(*args)
        phone.shell = shell
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"], body["whatsapp_restarts"]), (200, "sent", 1))
        self.assertNotIn("broken", [phone.state])

    def test_persistent_no_results_is_not_on_whatsapp_after_one_retry(self):
        phone = make_phone(self.NO_RESULTS)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"], body["whatsapp_restarts"]), (404, "not_on_whatsapp", 1))
        self.assertEqual(phone.sent, [])


class RestartTests(unittest.TestCase):
    def flaky_phone(self, failures):
        """Tapping the contact leaves WhatsApp on a broken screen `failures` times."""
        state = {"left": failures}

        def open_chat(p):
            if state["left"] > 0:
                state["left"] -= 1
                p.state = "broken"
            else:
                p.state = "chat"
        return make_phone(RESULT_ON_WA, on_tap={("results", "Dana"): open_chat},
                          screens={"broken": [node(text="Something went wrong")]})

    def test_restarts_whatsapp_and_succeeds(self):
        phone = self.flaky_phone(2)
        code, body = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual((code, body["status"], body["whatsapp_restarts"]), (200, "sent", 2))
        self.assertEqual(phone.force_stops, 2)
        self.assertEqual(phone.sent, ["Hi"])

    def test_gives_up_after_three_restarts(self):
        phone = self.flaky_phone(99)
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.http_status, 504)
        self.assertEqual(ctx.exception.extra["whatsapp_restarts"], 3)
        self.assertEqual(phone.force_stops, 3)
        self.assertEqual(phone.sent, [])

    def test_no_restart_after_send_tapped(self):
        def send_does_nothing(p):
            p.sent.append("tapped")             # box never clears
        phone = make_phone(RESULT_ON_WA, on_tap={("chat", f"{PKG}:id/send"): send_does_nothing})
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.extra["reason"], "send_unconfirmed")
        self.assertEqual(getattr(phone, "force_stops", 0), 0)
        self.assertEqual(phone.sent, ["tapped"])  # tapped exactly once

    def test_bad_input_and_locked_phone_not_restarted(self):
        phone = make_phone(RESULT_ON_WA, screens={"launcher": [
            node(rid="com.android.systemui:id/keyguard_root_view", package="com.android.systemui")]})
        phone.shell = lambda *a: ""
        with self.assertRaises(SendError) as ctx:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.status, "device_unavailable")
        self.assertEqual(sum(1 for e in phone.log if e[:2] == ("shell", "am")), 0)

    def test_stuck_screen_detected_quickly_and_restarted(self):
        phone = make_phone(RESULT_ON_WA, screens={"home": [
            node(text="Update WhatsApp", bounds=(0, 300, 1080, 400)),
            node(text="UPDATE", rid="android:id/button1", bounds=(700, 900, 1000, 1000))]})
        with self.assertRaises(SendError) as ctx, self.assertLogs("wa_sender", "INFO") as logs:
            make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(ctx.exception.extra["reason"], "unknown_screen")
        self.assertIn("Update WhatsApp", ctx.exception.detail)
        self.assertEqual(phone.force_stops, 3)
        backs = sum(1 for e in phone.log if e[:2] == ("key", "KEYCODE_BACK"))
        # per attempt (4): one Back on the stuck screen; none on the home screen
        # before WhatsApp is launched
        self.assertEqual(backs, 4)
        self.assertIn("screen shows: 'Update WhatsApp'", "\n".join(logs.output))

    def test_leftover_draft_is_cleared_before_typing(self):
        phone = make_phone(RESULT_ON_WA)
        phone.entry_text = "half typed from last time"
        code, _ = make_driver(phone).send("+972501234567", "Hi")
        self.assertEqual(code, 200)
        keys = [k for e in phone.log if e[0] == "key" for k in e[1:]]
        # both ways: where the cursor is depends on the text's direction
        self.assertGreaterEqual(min(keys.count("KEYCODE_DEL"), keys.count("KEYCODE_FORWARD_DEL")), 25)
        self.assertEqual(phone.sent, ["Hi"])

    def test_placeholder_is_not_a_draft(self):
        phone = make_phone(RESULT_ON_WA)            # empty box shows "Message"
        make_driver(phone).send("+972501234567", "Hi")
        self.assertFalse(any("KEYCODE_DEL" in e for e in phone.log))


class LoggingTests(unittest.TestCase):
    def test_every_adb_call_is_logged(self):
        import sys
        from wa_sender import adb
        with self.assertLogs("wa_sender.adb", "DEBUG") as logs:
            out = adb._exec([sys.executable, "-c", "print('hello')"], 10, device="PHONE1")
            with self.assertRaises(adb.AdbError):
                adb._exec([sys.executable, "-c", "import sys; sys.exit(3)"], 10)
        self.assertEqual(out.strip(), "hello")
        text = "\n".join(logs.output)
        self.assertIn("adb> ", text)
        self.assertIn("adb< exit=0", text)
        self.assertIn("'hello'", text)
        self.assertIn("adb< exit=3", text)

    def test_memory_buffer(self):
        import logging
        from wa_sender.logs import MemoryBuffer
        buf = MemoryBuffer(3)
        buf.setFormatter(logging.Formatter("%(message)s"))
        log = logging.getLogger("wa_sender.test_buffer")
        log.addHandler(buf)
        log.setLevel(logging.DEBUG)
        for i in range(5):
            log.debug("line %d", i)
        log.removeHandler(buf)
        self.assertEqual(buf.tail(0), ["line 2", "line 3", "line 4"])
        self.assertEqual(buf.tail(1), ["line 4"])


class DateTests(unittest.TestCase):
    words = load_config()["words"]

    def p(self, text, order="DMY"):
        return parse_divider(text, TODAY, self.words, order)

    def test_words(self):
        self.assertEqual(self.p("TODAY"), TODAY)
        self.assertEqual(self.p("Yesterday"), dt.date(2026, 11, 30))
        self.assertEqual(self.p("Saturday"), dt.date(2026, 11, 28))
        self.assertEqual(self.p("Tuesday"), dt.date(2026, 11, 24))   # same weekday = a week ago

    def test_dates(self):
        self.assertEqual(self.p("November 12, 2026"), dt.date(2026, 11, 12))
        self.assertEqual(self.p("12 November 2026"), dt.date(2026, 11, 12))
        self.assertEqual(self.p("November 12"), dt.date(2026, 11, 12))
        self.assertEqual(self.p("December 25"), dt.date(2025, 12, 25))  # future -> last year
        self.assertEqual(self.p("03/04/2026"), dt.date(2026, 4, 3))
        self.assertEqual(self.p("03/04/2026", "MDY"), dt.date(2026, 3, 4))
        self.assertIsNone(self.p("gibberish"))

    def test_normalize(self):
        self.assertEqual(normalize_number("(050) 123-4567"), "0501234567")
        with self.assertRaises(SendError):
            normalize_number("12")


if __name__ == "__main__":
    unittest.main()
