"""Drives the WhatsApp app on one phone to send one message."""

import base64
import datetime as dt
import logging
import os
import random
import re
import time
import unicodedata

from .dates import parse_divider
from .gboard import IME, CannotType, GboardError, GboardTyper
from .touch import Touch
from .ui import Screen

logger = logging.getLogger("wa_sender")


class SendError(Exception):
    """A failure that maps to an HTTP status and a response `status` value."""

    def __init__(self, http_status, status, detail, **extra):
        super().__init__(detail)
        self.http_status = http_status
        self.status = status
        self.detail = detail
        self.extra = extra        # additional fields for the JSON response


def bad_input(detail):
    return SendError(400, "error", detail)


def ui_error(detail, **extra):
    return SendError(500, "error", detail, **extra)


def timeout_error(detail):
    return SendError(504, "timeout", detail)


def device_unavailable(detail):
    return SendError(503, "device_unavailable", detail)


def normalize_number(number):
    if not isinstance(number, str):
        raise bad_input("number must be a string")
    cleaned = re.sub(r"[\s\-().]", "", number)
    if not re.fullmatch(r"\+?\d{6,15}", cleaned):
        raise bad_input(f"invalid phone number: {number!r}")
    return cleaned


def same_text(a, b):
    """Equal apart from white space (a screen read can show a newline as a space) and the
    invisible "show as emoji" mark, which keyboards add by themselves."""
    return " ".join(a.replace("\ufe0f", "").split()) == " ".join(b.replace("\ufe0f", "").split())


def split_characters(text):
    """Split into what a person sees as single characters: accents, Hebrew vowel points and
    the parts of multi-part emoji (skin tones, families, flags) stay with their base."""
    chars = []
    for c in text:
        prev = chars[-1] if chars else ""
        flag_half = "\U0001F1E6" <= c <= "\U0001F1FF"
        joins = prev and (unicodedata.category(c).startswith("M")        # accents, variation selectors
                          or c == "\u200d"                               # joins two emoji
                          or (prev[-1] == "\u200d" and len(prev) > 1)
                          or "\U0001F3FB" <= c <= "\U0001F3FF"           # skin tones
                          or "\U000E0020" <= c <= "\U000E007F"           # England/Scotland/Wales flags
                          or (flag_half and len(prev) == 1 and "\U0001F1E6" <= prev <= "\U0001F1FF")
                          or (prev == "\r" and c == "\n"))
        if joins:
            chars[-1] += c
        else:
            chars.append(c)
    return chars


class WhatsAppDriver:
    def __init__(self, adb, config, sleep=time.sleep, monotonic=time.monotonic,
                 uniform=random.uniform, today=dt.date.today, serial=None):
        self.adb = adb
        self.cfg = config
        self.pkg = config["package"]
        self.sel = config["selectors"]
        self.sleep = sleep
        self.monotonic = monotonic
        self.uniform = uniform
        self.today = today
        self.log = logging.LoggerAdapter(logger, {"device": serial or "-"})
        self.last_xml = None
        self.no_results_retried = False
        self.last_wake = None
        self.touch_mode = config["text_input"] == "gboard"     # touches instead of key events, am start...
        self.touch = Touch(self)
        self.last_action = None         # when the last UI interaction ended

    # ---------- low-level helpers ----------

    def pause(self):
        """Random human-like wait between UI interactions. Time already spent since the last
        one (reading the screen takes seconds) counts, so usually little or nothing is added."""
        seconds = self.uniform(self.cfg["delay_min"], self.cfg["delay_max"])
        elapsed = 0 if self.last_action is None else self.monotonic() - self.last_action
        left = max(0, seconds - elapsed)
        self.log.debug("pause %.2fs (%.2fs of %.2fs already passed)", left, min(elapsed, seconds), seconds)
        if left:
            self.sleep(left)

    def _result_pause(self):
        """Slight wait after the search result appeared, before tapping it."""
        self.sleep(self.uniform(self.cfg["result_delay_min"], self.cfg["result_delay_max"]))

    def _acted(self):
        self.last_action = self.monotonic()

    def screen(self):
        self.last_xml = self.adb.dump_ui()
        screen = Screen(self.last_xml, self.pkg)
        if self.log.isEnabledFor(logging.DEBUG):
            found = [name for name, sel in self.sel.items() if screen.find(sel)]
            self.log.debug("screen read: %d elements, recognised: %s",
                           len(screen.nodes), ", ".join(found) or "nothing")
            if not found:
                self.log.debug("screen shows: %s", screen.describe())
        return screen

    def wait_for(self, predicate, timeout, what):
        deadline = self.monotonic() + timeout
        while True:
            screen = self.screen()
            if predicate(screen):
                return screen
            if self.monotonic() >= deadline:
                self.log.warning("timed out after %ss waiting for %s", timeout, what)
                raise timeout_error(f"timed out waiting for {what}")
            self.sleep(self.cfg["poll_interval"])

    def tap(self, node, label="", pause=None):
        if node is None:
            raise ui_error(f"{label or 'element'} not found on the screen", reason="element_missing")
        (pause or self.pause)()
        x, y = node.center
        self.log.info("tap %s at (%d, %d)", label or repr(node.text or node.desc or node.rid), x, y)
        self.adb.tap(x, y)
        self._acted()

    def key(self, *keys):
        self.pause()
        self.log.info("key %s", " ".join(keys) if len(keys) < 4 else f"{keys[0]} +{len(keys) - 1} more")
        self.adb.keyevent(*keys)
        self._acted()

    def back(self):
        self._navigate("Back", self.touch.back, "KEYCODE_BACK")

    def home(self):
        self._navigate("Home", self.touch.home, "KEYCODE_HOME")

    def _navigate(self, name, touch, key):
        if not self.touch_mode:
            return self.key(key)
        self.pause()
        self.log.info("%s (swipe)", name)
        touch()
        self._acted()

    def _wake(self):
        """There is no touch that wakes a phone, so only press the key if the screen is off."""
        if self.touch_mode and "mWakefulness=Awake" in (self.adb.shell("dumpsys", "power") or ""):
            return
        self.key("KEYCODE_WAKEUP")

    def _key_gap(self, previous):
        """Random wait before the next key: very short, longer after a word or a sentence."""
        def pick(name):
            return self.uniform(self.cfg[f"{name}_min"], self.cfg[f"{name}_max"])
        gap = pick("key_delay")
        if previous == " ":
            gap += pick("word_pause")
            if self.uniform(0, 1) < self.cfg["thinking_pause_chance"]:
                gap += pick("thinking_pause")
        elif previous in (".", ",", "!", "?", ":", ";", "\n", "\r\n", "\r"):
            gap += pick("sentence_pause")
        return gap

    def _type_each(self, text, type_one):
        """Type one character at a time with a very short random wait in between."""
        previous = None
        for i, char in enumerate(split_characters(text)):
            if i:
                self.sleep(self._key_gap(previous))
            type_one(char)
            previous = char
        self._acted()

    def _broadcast_char(self, char):
        """Typing through ADBKeyboard does not count as using the phone: the screen would go
        off during a long message and characters get lost. Pressing Shift now and then does
        count and types nothing (KEYCODE_WAKEUP does not restart the screen timeout)."""
        now = self.monotonic()
        if self.last_wake is None or now - self.last_wake >= self.cfg["typing_wake_interval"]:
            self.last_wake = now
            self.adb.keyevent("KEYCODE_SHIFT_LEFT")
        self.adb.shell("am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg",
                       base64.b64encode(char.encode("utf-8")).decode("ascii"))

    def type_text(self, text):
        mode = self.cfg["text_input"]
        if mode == "gboard":
            self._type_with_gboard(text)
            return
        plain = text.isascii() and "\n" not in text and "%s" not in text
        if mode == "input" or (mode == "auto" and plain):
            if not plain:
                raise bad_input("text_input=input supports only single-line ASCII text")
            self.pause()
            self.log.info("type %d characters (adb input)", len(text))
            self._type_each(text, lambda c: self.adb.shell("input", "text", "%s" if c == " " else c))
        else:
            self._type_with_adbkeyboard(text)

    def _type_with_gboard(self, text):
        """Tap the text on Gboard; only characters it doesn't have go through ADBKeyboard.
        If Gboard can't be used this is an error: the text is never typed another way."""
        self._open_gboard()
        self.pause()
        self.log.info("type %d characters (Gboard)", len(text))
        typer = GboardTyper(self)
        chars = split_characters(text)
        try:
            for i, char in enumerate(chars):
                if i:
                    started = self.monotonic()
                    if typer.kb is None:
                        typer.read()        # during the wait, not on top of it
                    self.sleep(max(0, self._key_gap(chars[i - 1]) - (self.monotonic() - started)))
                try:
                    try:
                        typer.type_char(char)
                    except CannotType as e:
                        self.log.info("not on Gboard (%s); looking once more", e)
                        typer.kb = None
                        typer.type_char(char)
                except CannotType as e:
                    self.log.warning("not on Gboard (%s); last resort: ADBKeyboard for %r", e, char)
                    self._type_missing(char, typer)
        except (GboardError, LookupError, ValueError, StopIteration) as e:
            self._clear_entry(len(text))
            raise ui_error(f"typing with Gboard failed ({e}); nothing sent")
        self._acted()

    def _open_gboard(self):
        """Make Gboard the phone's keyboard (a run that was cut off can leave ADBKeyboard
        selected) and make sure it is on the screen."""
        if not getattr(self.adb, "reader", None):
            raise SendError(503, "device_unavailable", "Gboard cannot be used: the fast screen "
                            "reader is not running on the phone; nothing sent")
        current = self.adb.shell("settings", "get", "secure", "default_input_method").strip()
        if not current.startswith(IME):
            ime = next((i.strip() for i in self.adb.shell("ime", "list", "-a", "-s").splitlines()
                        if i.strip().startswith(IME)), None)
            if not ime:
                raise SendError(503, "device_unavailable", "Gboard is not installed on the phone; nothing sent")
            self.log.info("the phone's keyboard is %s; switching it to Gboard", current)
            self.adb.shell("ime", "enable", ime)
            self.adb.shell("ime", "set", ime)
            self.sleep(self.cfg["keyboard_switch_settle"])
        for _ in range(3):
            if self.adb.keyboard_ui():
                return
            # the tap missed, e.g. the box moved while the previous keyboard was closing
            screen = self._settled_screen()
            box = screen.first(self.sel["message_entry"]) or screen.first(self.sel["search_field"])
            if box is None:
                break
            self.log.info("no keyboard on the screen; tapping the text box again")
            self.adb.tap(*box.center)
            self.sleep(self.cfg["keyboard_switch_settle"])
        if not self.adb.keyboard_ui():
            raise ui_error("Gboard did not open; nothing sent")

    def _type_missing(self, text, typer):
        package = self.cfg["adbkeyboard_ime"].split("/")[0]
        if not self.adb.is_package_installed(package):
            self._clear_entry(1000)
            raise bad_input(f"Gboard cannot type {text!r}; install ADBKeyboard ({package}) on the "
                            "phone to send it")
        self._type_with_adbkeyboard(text)
        self.sleep(self.cfg["keyboard_switch_settle"])      # Gboard is coming back
        typer.kb = None

    def _type_with_adbkeyboard(self, text):
        ime = self.cfg["adbkeyboard_ime"]
        previous = self.adb.shell("settings", "get", "secure", "default_input_method").strip()
        self.adb.shell("ime", "enable", ime)
        self.adb.shell("ime", "set", ime)
        try:
            self.sleep(self.cfg["keyboard_switch_settle"])      # until then characters get lost
            self.log.info("type %d characters (ADBKeyboard)", len(text))
            if self.touch_mode:
                self.last_wake = self.monotonic()       # one character needs no Shift
            self._type_each(text, self._broadcast_char)
        finally:
            if previous and previous != "null" and previous != ime:
                self.adb.shell("ime", "set", previous)

    def check_text_input_possible(self, text):
        mode = self.cfg["text_input"]
        plain = text.isascii() and "\n" not in text and "%s" not in text
        needs_keyboard = mode == "adbkeyboard" or (mode == "auto" and not plain)
        if mode == "input" and not plain:
            raise bad_input("text_input=input supports only single-line ASCII text")
        if needs_keyboard:
            package = self.cfg["adbkeyboard_ime"].split("/")[0]
            if not self.adb.is_package_installed(package):
                raise bad_input("message contains non-ASCII characters or newlines; "
                                f"install ADBKeyboard ({package}) on the phone to send it")

    # ---------- screens ----------

    def _is_locked(self, screen):
        return bool(screen.find(self.sel["lock_screen"])) and not screen.has_package(self.pkg)

    def _settled_screen(self):
        """The screen once two reads agree and it shows something: between two screens
        WhatsApp is blank for a moment, which must not be answered with another Back."""
        screen = self.screen()
        for _ in range(8):
            before = screen.signature()
            self.sleep(self.cfg["poll_interval"])
            screen = self.screen()
            if screen.signature() == before and any(n.text.strip() or n.desc.strip() for n in screen.nodes):
                break
        return screen

    def go_home(self):
        """Bring WhatsApp to its Chats screen and return that screen."""
        self._wake()
        previous = None
        for _ in range(self.cfg["home_attempts"]):
            screen = self.screen()
            if not screen.first(self.sel["new_chat"]):
                screen = self._settled_screen()
            if previous is not None and screen.signature() == previous:
                self.sleep(1)               # maybe just slow to react
                screen = self.screen()
            if previous is not None and screen.signature() == previous:
                # Back changed nothing: a screen we cannot leave this way (popup, notice...).
                raise ui_error("WhatsApp is stuck on a screen that Back does not close. "
                               f"Screen shows: {screen.describe(400)}", reason="unknown_screen")
            if self._is_locked(screen):
                raise device_unavailable("phone is locked; unlock it or disable the screen lock")
            if not screen.has_package(self.pkg):
                self._leave_foreign_screen(screen)
                self.launch_whatsapp()
                screen = self.wait_for(
                    lambda s: s.has_package(self.pkg) or self._is_locked(s),
                    self.cfg["screen_timeout"], "WhatsApp to open")
                if self._is_locked(screen):
                    raise device_unavailable("phone is locked; unlock it or disable the screen lock")
            if screen.first(self.sel["new_chat"]):
                self.log.info("on the Chats screen")
                return screen
            tab = screen.first(self.sel["chats_tab"])
            if tab:
                self.tap(tab)
                screen = self.screen()
                if screen.first(self.sel["new_chat"]):
                    self.log.info("on the Chats screen")
                    return screen
            self.log.info("not on the Chats screen yet (screen shows: %s); pressing Back",
                          screen.describe(600))
            previous = screen.signature()
            self.back()
        raise ui_error("could not reach the WhatsApp Chats screen")

    def _leave_foreign_screen(self, screen):
        """Something other than WhatsApp is in front: get to the home screen."""
        if screen.find(self.sel["recents"]):
            self.log.info("the recent-apps screen is open; pressing Home")
            self.home()
        elif self._is_launcher(screen):
            self.log.info("on the home screen")
        else:
            # another app, a share sheet, a dialog: Back closes dialogs/share sheets that
            # would stay on top of WhatsApp, Home leaves other apps
            self.log.info("WhatsApp is not in front (screen shows: %s); closing it",
                          screen.describe(300))
            self.back()
            self.home()

    def _is_launcher(self, screen):
        pattern = self.cfg["launcher_package"]
        return bool(pattern) and any(n.package and re.search(pattern, n.package)
                                     for n in screen.nodes if n.package != "android")

    def launch_whatsapp(self):
        """Start WhatsApp's main activity (falls back to monkey if it cannot be resolved)."""
        if self.touch_mode:
            if not self.touch.open_whatsapp(self.screen()):
                raise device_unavailable(f"no {self.cfg['whatsapp_label']} icon on the phone's first home "
                                         "screen page; put it there")
            return
        self.pause()
        component = None
        try:
            out = self.adb.shell("cmd", "package", "resolve-activity", "--brief",
                                 "-c", "android.intent.category.LAUNCHER", self.pkg)
            lines = [l.strip() for l in (out or "").splitlines() if "/" in l]
            component = lines[-1] if lines else None
        except Exception as e:
            self.log.info("could not resolve WhatsApp's launch activity: %s", e)
        if component:
            self.log.info("launching WhatsApp (%s)", component)
            self.adb.shell("am", "start", "-n", component)
        else:
            self.log.info("launching WhatsApp (monkey)")
            self.adb.shell("monkey", "-p", self.pkg, "-c", "android.intent.category.LAUNCHER", "1")
        self._acted()

    def find_contact(self, number, screen):
        """From the Chats screen (as just read), search the number. Returns (row_node, name) or None."""
        self.tap(screen.first(self.sel["new_chat"]), "New chat")
        screen = self.wait_for(lambda s: s.first(self.sel["search_button"])
                               or s.first(self.sel["search_field"]),
                               self.cfg["screen_timeout"], "the New chat screen")
        if not screen.first(self.sel["search_field"]):
            self.tap(screen.first(self.sel["search_button"]), "Search")
            screen = self.wait_for(lambda s: s.first(self.sel["search_field"]),
                                   self.cfg["screen_timeout"], "the search box")
        self.sleep(self.cfg["search_open_settle"])
        self.type_text(number)
        self.sleep(self.cfg["search_settle"])
        self._retype_if_no_results(number)

        # Results can take a moment (WhatsApp may look the number up online). While it
        # does, it can show "No results found" - that is not an answer yet.
        try:
            screen = self.wait_for(self._search_finished, self.cfg["search_timeout"], "search results")
        except SendError:
            screen = self.screen()
            self._check_search_error(screen)
            if not (screen.has_package(self.pkg) and screen.first(self.sel["search_field"])):
                # WhatsApp was closed or replaced mid-search: that says nothing about the number
                raise ui_error("WhatsApp left the search screen before results appeared "
                               f"(screen shows: {screen.describe(300)})", reason="search_interrupted")
            if screen.first(self.sel["no_results"]) and not self.no_results_retried:
                # WhatsApp sometimes stays on "No results found" for a number that is on
                # WhatsApp; restarting it has fixed that every time. Retry once.
                self.no_results_retried = True
                raise ui_error("WhatsApp still shows 'No results found'; restarting it to search "
                               "again", reason="no_results_retry")
            self.log.info("no search results")
            return None
        self._check_search_error(screen)
        if not self._is_the_result(screen, number):
            screen = self._settled_results(screen)
        self._check_number_typed(screen, number)
        rows = self._whatsapp_rows(screen)
        all_rows = [n.text for n in screen.find(self.sel["contact_row_name"])]
        self.log.info("search results: %s; on WhatsApp: %s",
                      all_rows or "none", [n.text for n in rows] or "none")
        if not rows:
            return None
        return rows[0], rows[0].text

    def open_chat(self, row, name):
        """Tap the contact and wait for the chat, answering WhatsApp's prompts on the way."""
        self.tap(row, f"contact {name!r}", pause=self._result_pause)
        answered = None             # the prompt just answered; it may take a moment to close
        for _ in range(4):
            chat = self.wait_for(lambda s: s.signature() != answered
                                 and (s.first(self.sel["message_entry"])
                                      or s.first(self.sel["chat_prompt_buttons"])),
                                 self.cfg["screen_timeout"], "the chat to open")
            button = chat.first(self.sel["chat_prompt_buttons"])
            if button is None:
                self.log.info("chat with %r is open", name)
                return chat
            self.log.info("WhatsApp asks before opening the chat (%s); tapping %r",
                          chat.describe(200), button.text)
            self.tap(button, button.text)
            answered = chat.signature()
        raise ui_error("the chat did not open: WhatsApp keeps showing prompts", reason="chat_prompts")

    def _search_finished(self, screen):
        """A WhatsApp contact, the number listed with an Invite button / under 'Invite',
        or WhatsApp's search error (no point waiting for results then)."""
        return bool(self._whatsapp_rows(screen) or screen.find(self.sel["invite_button"])
                    or screen.find(self.sel["invite_header"]) or screen.first(self.sel["search_error"]))

    def _retype_if_no_results(self, number):
        """WhatsApp sometimes stays on "No results found" for a number that is on WhatsApp.
        Deleting and retyping the last digit makes it search again, without a restart."""
        try:
            self.wait_for(lambda s: self._search_finished(s) or not s.first(self.sel["no_results"]),
                          self.cfg["no_results_retype_after"], "results instead of 'No results found'")
        except SendError:
            self.log.info("'No results found' stays; retyping the last digit")
            if self.touch_mode:
                try:
                    GboardTyper(self).delete()
                except GboardError as e:
                    raise ui_error(f"could not delete the last digit ({e})")
                self._acted()
            else:
                self.key("KEYCODE_DEL")
            self.type_text(number[-1])
            self.sleep(self.cfg["search_settle"])

    def _is_the_result(self, screen, number):
        """One WhatsApp contact listed while the search box shows the whole number: tap it
        right away. Anything less clear is read again (_settled_results)."""
        return len(self._whatsapp_rows(screen)) == 1 and \
            self._number_shown(screen) == re.sub(r"\D", "", number)

    def _number_shown(self, screen):
        field = screen.first(self.sel["search_field"])
        return re.sub(r"\D", "", field.text) if field else ""

    def _settled_results(self, screen):
        """Read again until two reads in a row list the same results. The number is typed digit
        by digit, so the first list may still be for only part of it (other contacts).
        Without a WhatsApp contact it waits longer: WhatsApp may still be looking online,
        and "not on WhatsApp" is a final answer."""
        def listed(s):
            return [(n.text, n.bounds) for key in ("contact_row_name", "invite_header", "invite_button")
                    for n in s.find(self.sel[key])]
        deadline = self.monotonic() + self.cfg["search_timeout"]
        while True:
            previous = listed(screen)
            self.sleep(self.cfg["poll_interval"])
            screen = self.screen()
            self._check_search_error(screen)
            if listed(screen) == previous and (
                    self._whatsapp_rows(screen)
                    or self.monotonic() - self.last_action >= self.cfg["not_found_settle"]):
                return screen
            if self.monotonic() >= deadline:
                raise ui_error("the search results kept changing", reason="search_unstable")

    def _check_number_typed(self, screen, number):
        """Never use results for a different number (e.g. a digit got lost while typing)."""
        shown = self._number_shown(screen)
        if shown and shown != re.sub(r"\D", "", number):      # no digits: only a hint is readable
            raise ui_error(f"the number was not typed correctly (search box shows {shown})",
                           reason="number_mistyped")

    def _check_search_error(self, screen):
        """WhatsApp shows "No internet connection" / "Something went wrong" + Try Again instead
        of results: the search didn't run, so the number must not be reported as not on WhatsApp.
        503: nothing was sent, try again later (every number would fail the same way now)."""
        if not screen.first(self.sel["search_error"]):
            return
        shown = " - ".join(n.text for n in screen.find(self.sel["search_error_text"]) if n.text) \
            or screen.describe(200)
        raise SendError(503, "device_unavailable",
                        f"WhatsApp on the phone couldn't search for the number ({shown})",
                        reason="search_failed")

    def _whatsapp_rows(self, screen):
        """Contact rows that are WhatsApp users (not in the 'Invite' section)."""
        rows = screen.find(self.sel["contact_row_name"])
        headers = screen.find(self.sel["invite_header"])
        invite_top = min((h.top for h in headers), default=None)
        invite_buttons = screen.find(self.sel["invite_button"])
        actions = screen.find(self.sel["action_rows"])
        actions_top = min((a.top for a in actions), default=None)
        action_ids = set(map(id, actions + screen.find(self.sel["no_results"])))
        result = []
        for row in rows:
            if id(row) in action_ids:
                continue                    # "Share invite link", "Contacts help"...
            if actions_top is not None and row.top >= actions_top:
                continue                    # search results end where the action rows start
            if invite_top is not None and row.top > invite_top:
                continue
            cy = row.center[1]
            if any(b.top <= cy <= b.bottom for b in invite_buttons):
                continue
            result.append(row)
        return result

    def _date_headers(self, screen):
        """Date header elements in an open chat, top to bottom.

        Uses the `date_divider` selector; if that finds nothing (WhatsApp changed
        its ids), falls back to any centred WhatsApp text that reads as a date
        and is not part of a message.
        """
        headers = screen.find(self.sel["date_divider"])
        if not headers:
            excluded = set(map(id, screen.find(self.sel["message_text"])
                               + screen.find(self.sel["message_time"])
                               + screen.find(self.sel["message_entry"])))
            w, _ = screen.size
            headers = [n for n in screen.nodes
                       if n.package == self.pkg and n.text.strip() and id(n) not in excluded
                       and abs(n.center[0] - w / 2) < w * 0.15
                       and self._parse_date(n.text) is not None]
        return sorted(headers, key=lambda n: n.top)

    def _parse_date(self, text):
        return parse_divider(text, self.today(), self.cfg["words"], self.cfg["date_order"])

    def _bubbles(self, screen):
        return screen.find(self.sel["message_time"]) + screen.find(self.sel["message_text"])

    def last_exchange_date(self, screen):
        """Read the open chat. Returns the date of the newest message, or None if there are none.

        Only a date header with a message under it counts: WhatsApp also puts a header
        (e.g. "Today") above notices such as "Messages are end-to-end encrypted" or
        "This business uses a secure service from Meta", which are not messages.
        The chat opens at its newest message; if no header is above it, scroll up until
        one appears. Not finding one is a bug and is reported.
        """
        max_scrolls = self.cfg["max_scrolls"]
        rejected = set()           # headers seen with no message under them
        for attempt in range(max_scrolls + 1):
            headers = self._date_headers(screen)
            bubbles = self._bubbles(screen)
            self.log.info("date headers on screen: %s; messages on screen: %d",
                          [n.text for n in headers] or "none", len(bubbles))
            if attempt == 0 and not bubbles:
                self.log.info("chat has no messages%s",
                              " (only notices under the date header)" if headers else "")
                return None
            if attempt == 0:
                newest = max(b.top for b in bubbles)
                candidates = [h for h in headers if h.top < newest]
            else:
                # scrolling up brings new content in from the top; the first new header is
                # the day of everything between it and the newest message
                candidates = [h for h in headers if h.text.strip() not in rejected]
            if candidates:
                header = candidates[-1]
                date = self._parse_date(header.text)
                if date is None:
                    raise ui_error(f"could not read chat date header {header.text!r}; "
                                   "check the phone language / 'words' and 'date_order' config",
                                   reason="last_message_date_unreadable")
                return date
            rejected.update(h.text.strip() for h in headers)
            if attempt == max_scrolls:
                self.log.error("still no date header after %d scrolls (safety limit)", max_scrolls)
                break
            # Messages are visible but their date header is above: scroll up.
            w, h = screen.size
            before = [(n.text, n.desc, n.bounds) for n in screen.nodes]
            distance = int(h * self.cfg["swipe_fraction"])
            y1 = int(h * 0.3)
            self.pause()
            self.log.info("no date header above the newest message, scrolling up (scroll %d)",
                          attempt + 1)
            self.adb.swipe(w // 2, y1, w // 2, y1 + distance, self.cfg["swipe_duration_ms"])
            self._acted()
            screen = self.screen()
            if [(n.text, n.desc, n.bounds) for n in screen.nodes] == before:
                self.log.error("screen did not change after scrolling: reached the top of the "
                               "chat without finding a date header")
                break
        raise ui_error("BUG: no date header found in the chat although it has messages; "
                       "nothing sent. Check the log and the files in debug_dir, and the "
                       "'date_divider' selector.",
                       reason="last_message_date_not_found")

    # ---------- the whole job ----------

    def send(self, number, message, skip_if_contacted_within_days=0):
        """Send one message. If operating WhatsApp fails, force-stop it and start over,
        up to `whatsapp_restarts` times - but never once Send may have been tapped."""
        number = normalize_number(number)
        if not isinstance(message, str) or not message.strip():
            raise bad_input("message must be a non-empty string")
        try:
            skip_days = int(skip_if_contacted_within_days or 0)
        except (TypeError, ValueError):
            raise bad_input("skip_if_contacted_within_days must be an integer")
        if skip_days < 0:
            raise bad_input("skip_if_contacted_within_days must be >= 0")
        self.check_text_input_possible(message)

        restarts = self.cfg["whatsapp_restarts"]
        self.no_results_retried = False
        for attempt in range(restarts + 1):
            self.send_tapped = False
            try:
                code, body = self._send(number, message, skip_days)
                body["whatsapp_restarts"] = attempt
                return code, body
            except SendError as e:
                self.log.error("%s: %s", e.status, e.detail)
                if e.http_status >= 500:
                    self.save_debug(e.extra.get("reason") or e.status)
                retryable = e.http_status in (500, 504) and not self.send_tapped
                if not retryable or attempt == restarts:
                    e.extra["whatsapp_restarts"] = attempt
                    if retryable:
                        self.log.error("giving up after %d WhatsApp restart(s)", attempt)
                    raise
                self.log.warning("WhatsApp did not behave as expected; closing and "
                                 "restarting it (restart %d/%d)", attempt + 1, restarts)
                self.restart_whatsapp()
            except Exception:
                self.log.exception("unexpected failure")
                self.save_debug("exception")
                raise

    def restart_whatsapp(self):
        if self.touch_mode and self.touch.close_whatsapp():
            self.log.info("WhatsApp closed; it will be reopened")
            return
        if self.touch_mode:
            self.log.warning("could not swipe WhatsApp away; force-stopping it instead")
        self.pause()
        self.adb.shell("am", "force-stop", self.pkg)
        self._acted()
        self.log.info("WhatsApp force-stopped; it will be reopened")

    def save_debug(self, label):
        """Save the last screen layout and a screenshot to debug_dir, if configured."""
        folder = self.cfg.get("debug_dir")
        if not folder:
            return
        try:
            os.makedirs(folder, exist_ok=True)
            base = os.path.join(folder, f"{dt.datetime.now():%Y%m%d-%H%M%S}_{label}")
            if self.last_xml:
                with open(base + ".xml", "w", encoding="utf-8") as f:
                    f.write(self.last_xml)
            png = self.adb.screenshot()
            with open(base + ".png", "wb") as f:
                f.write(png)
            self.log.info("debug files saved: %s.xml / .png", base)
        except Exception as e:
            self.log.warning("could not save debug files: %s", e)

    def _send(self, number, message, skip_days):
        self.log.info("--- sending to %s (skip if contacted within %d days)", number, skip_days)
        found = self.find_contact(number, self.go_home())
        if not found:
            self.log.info("result: %s is not on WhatsApp", number)
            self.back()
            return 404, {"status": "not_on_whatsapp"}
        row, name = found
        chat = self.open_chat(row, name)

        if skip_days > 0:
            last = self.last_exchange_date(chat)
            if last is None:
                # really no conversation, or are the messages still loading?
                self.sleep(self.cfg["empty_chat_settle"])
                last = self.last_exchange_date(self.screen())
            if last is not None:
                days_ago = (self.today() - last).days
                self.log.info("last message: %s (%d day(s) ago)", last.isoformat(), days_ago)
                if days_ago < skip_days:
                    self.log.info("result: skipped, last message %d day(s) ago < %d", days_ago, skip_days)
                    self.leave_chat()
                    return 409, {"status": "skipped", "reason": "recent_conversation",
                                 "contact_name": name,
                                 "last_message_date": last.isoformat(), "days_ago": days_ago}
            chat = self.screen()

        entry = chat.first(self.sel["message_entry"])
        if entry is None:
            raise ui_error("message box not found in the chat")
        draft = self._entry_text(entry)
        if draft and self.touch_mode:
            self.pause()
            self.touch.tap_text_end(entry, draft)
            self._acted()
        else:
            self.tap(entry, "message box")
        if draft:
            # e.g. left over from an earlier attempt (WhatsApp keeps drafts after a restart)
            self.log.info("message box already contains %d characters; clearing it", len(draft))
            self._clear_entry(len(draft))
            try:
                chat = self.wait_for(lambda s: (lambda e: e is not None and not self._entry_text(e))(
                                         s.first(self.sel["message_entry"])), 2, "the message box to clear")
            except SendError:
                chat = self.screen()
            entry = chat.first(self.sel["message_entry"])
            if entry is None or self._entry_text(entry):
                raise ui_error("could not clear the text already in the message box; nothing sent")
        self.type_text(message)
        chat = self._wait_typed(message)
        entry = chat.first(self.sel["message_entry"])
        typed = entry.text if entry else ""
        if not same_text(typed, message):
            self._clear_entry(len(message) + len(typed))
            raise ui_error(f"message was not typed correctly (box shows {typed!r}); nothing sent")

        send_button = chat.first(self.sel["send_button"])
        if send_button is None:
            self._clear_entry(len(message) + len(typed))
            raise ui_error("send button not found; nothing sent")
        self.send_tapped = True          # from here on never retry: it could send twice
        self.tap(send_button, "Send")

        try:
            self.wait_for(lambda s: (lambda e: e is not None and e.text.strip() != typed.strip())(
                              s.first(self.sel["message_entry"])),
                          self.cfg["screen_timeout"], "the message to be sent")
        except SendError:
            raise ui_error("Send was tapped but the message box did not clear; the message may "
                           "or may not have been sent (not retried to avoid sending twice)",
                           reason="send_unconfirmed")
        self.log.info("result: sent to %s (%s)", number, name)
        self.leave_chat()
        return 200, {"status": "sent", "contact_name": name}

    def _wait_typed(self, message):
        """The screen once the message box shows the message (the end may take a moment)."""
        try:
            return self.wait_for(lambda s: (lambda e: e is not None and same_text(e.text, message))(
                                     s.first(self.sel["message_entry"])), 2, "the typed text to show")
        except SendError:
            return self.screen()

    def leave_chat(self):
        """Best effort: press Back until the chat is closed. Twice before looking, as the first
        Back may only hide the keyboard; if it didn't, the second just leaves the search.
        Never turns a finished send into an error."""
        try:
            for _ in range(2):
                self.back()
                self.back()
                try:
                    self.wait_for(lambda s: not s.first(self.sel["message_entry"]), 2, "the chat to close")
                except SendError:
                    continue
                self.log.info("left the chat")
                return
            self.log.warning("still in the chat after pressing Back 4 times")
        except Exception as e:
            self.log.warning("could not leave the chat: %s", e)

    def _entry_text(self, entry):
        """Text in the message box, ignoring the grey placeholder ("Message")."""
        text = entry.text.strip()
        if not text or re.fullmatch(self.cfg["entry_placeholder"], text, re.IGNORECASE):
            return ""
        return text

    def _clear_entry(self, count):
        """Best effort: delete the draft so nothing is left half-typed. Deletes both ways from
        wherever the cursor is: MOVE_END goes to the wrong side in Hebrew text."""
        if self.touch_mode:
            try:
                if not self.touch.clear_entry():
                    self.log.warning("could not empty the message box")
            except Exception as e:
                self.log.warning("could not empty the message box: %s", e)
            return
        try:
            for key in ("KEYCODE_DEL", "KEYCODE_FORWARD_DEL"):
                left = count + 5
                while left > 0:
                    self.key(*[key] * min(left, 200))
                    left -= 200
        except Exception:
            pass
