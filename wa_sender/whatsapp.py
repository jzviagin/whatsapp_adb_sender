"""Drives the WhatsApp app on one phone to send one message."""

import base64
import datetime as dt
import random
import re
import time

from .dates import parse_divider
from .ui import Screen


class SendError(Exception):
    """A failure that maps to an HTTP status and a response `status` value."""

    def __init__(self, http_status, status, detail):
        super().__init__(detail)
        self.http_status = http_status
        self.status = status
        self.detail = detail


def bad_input(detail):
    return SendError(400, "error", detail)


def ui_error(detail):
    return SendError(500, "error", detail)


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


class WhatsAppDriver:
    def __init__(self, adb, config, sleep=time.sleep, monotonic=time.monotonic,
                 uniform=random.uniform, today=dt.date.today, log=None):
        self.adb = adb
        self.cfg = config
        self.pkg = config["package"]
        self.sel = config["selectors"]
        self.sleep = sleep
        self.monotonic = monotonic
        self.uniform = uniform
        self.today = today
        self.log = log or (lambda msg: None)

    # ---------- low-level helpers ----------

    def pause(self):
        """Random human-like wait before every UI interaction."""
        self.sleep(self.uniform(self.cfg["delay_min"], self.cfg["delay_max"]))

    def screen(self):
        return Screen(self.adb.dump_ui(), self.pkg)

    def wait_for(self, predicate, timeout, what):
        deadline = self.monotonic() + timeout
        while True:
            screen = self.screen()
            if predicate(screen):
                return screen
            if self.monotonic() >= deadline:
                raise timeout_error(f"timed out waiting for {what}")
            self.sleep(self.cfg["poll_interval"])

    def tap(self, node):
        self.pause()
        x, y = node.center
        self.adb.tap(x, y)

    def key(self, *keys):
        self.pause()
        self.adb.keyevent(*keys)

    def back(self):
        self.key("KEYCODE_BACK")

    def type_text(self, text):
        mode = self.cfg["text_input"]
        plain = text.isascii() and "\n" not in text and "%s" not in text
        if mode == "input" or (mode == "auto" and plain):
            if not plain:
                raise bad_input("text_input=input supports only single-line ASCII text")
            self.pause()
            self.adb.shell("input", "text", text.replace(" ", "%s"))
        else:
            self._type_with_adbkeyboard(text)

    def _type_with_adbkeyboard(self, text):
        ime = self.cfg["adbkeyboard_ime"]
        previous = self.adb.shell("settings", "get", "secure", "default_input_method").strip()
        self.adb.shell("ime", "enable", ime)
        self.adb.shell("ime", "set", ime)
        try:
            self.pause()
            b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            self.adb.shell("am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64)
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

    def go_home(self):
        """Bring WhatsApp to its Chats screen and return that screen."""
        self.key("KEYCODE_WAKEUP")
        for _ in range(self.cfg["home_attempts"]):
            screen = self.screen()
            if self._is_locked(screen):
                raise device_unavailable("phone is locked; unlock it or disable the screen lock")
            if not screen.has_package(self.pkg):
                self.pause()
                self.adb.shell("monkey", "-p", self.pkg,
                               "-c", "android.intent.category.LAUNCHER", "1")
                screen = self.wait_for(
                    lambda s: s.has_package(self.pkg) or self._is_locked(s),
                    self.cfg["screen_timeout"], "WhatsApp to open")
                if self._is_locked(screen):
                    raise device_unavailable("phone is locked; unlock it or disable the screen lock")
            if screen.first(self.sel["new_chat"]):
                return screen
            tab = screen.first(self.sel["chats_tab"])
            if tab:
                self.tap(tab)
                screen = self.screen()
                if screen.first(self.sel["new_chat"]):
                    return screen
            self.back()
        raise ui_error("could not reach the WhatsApp Chats screen")

    def find_contact(self, number):
        """From the Chats screen, search the number. Returns (row_node, name) or None."""
        screen = self.screen()
        self.tap(screen.first(self.sel["new_chat"]))
        screen = self.wait_for(lambda s: s.first(self.sel["search_button"])
                               or s.first(self.sel["search_field"]),
                               self.cfg["screen_timeout"], "the New chat screen")
        if not screen.first(self.sel["search_field"]):
            self.tap(screen.first(self.sel["search_button"]))
            screen = self.wait_for(lambda s: s.first(self.sel["search_field"]),
                                   self.cfg["screen_timeout"], "the search box")
        self.type_text(number)

        # Results can take a moment (WhatsApp may look the number up online).
        try:
            screen = self.wait_for(lambda s: self._whatsapp_rows(s) or s.first(self.sel["no_results"]),
                                   self.cfg["search_timeout"], "search results")
        except SendError:
            return None
        self.sleep(self.cfg["poll_interval"])       # let the list settle, then read again
        screen = self.screen()
        rows = self._whatsapp_rows(screen)
        if not rows:
            return None
        return rows[0], rows[0].text

    def _whatsapp_rows(self, screen):
        """Contact rows that are WhatsApp users (not in the 'Invite' section)."""
        rows = screen.find(self.sel["contact_row_name"])
        headers = screen.find(self.sel["invite_header"])
        invite_top = min((h.top for h in headers), default=None)
        invite_buttons = screen.find(self.sel["invite_button"])
        result = []
        for row in rows:
            if invite_top is not None and row.top > invite_top:
                continue
            cy = row.center[1]
            if any(b.top <= cy <= b.bottom for b in invite_buttons):
                continue
            result.append(row)
        return result

    def last_exchange_date(self, screen):
        """Read the open chat. Returns the date of the newest message, or None if there are none."""
        for attempt in range(self.cfg["max_scrolls"] + 1):
            dividers = sorted(screen.find(self.sel["date_divider"]), key=lambda n: n.top)
            if dividers:
                newest = dividers[-1]
                date = parse_divider(newest.text, self.today(), self.cfg["words"],
                                     self.cfg["date_order"])
                if date is None:
                    raise ui_error(f"could not read chat date header {newest.text!r}; "
                                   "check the phone language / 'words' and 'date_order' config")
                return date
            if attempt == 0 and not screen.find(self.sel["message_time"]):
                return None                           # chat has no messages
            # Messages are visible but their date header is above: scroll up.
            w, h = screen.size
            self.pause()
            self.adb.swipe(w // 2, int(h * 0.35), w // 2, int(h * 0.75))
            screen = self.screen()
        raise ui_error("could not find a date header in the chat")

    # ---------- the whole job ----------

    def send(self, number, message, skip_if_contacted_within_days=0):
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

        self.log(f"opening WhatsApp for {number}")
        self.go_home()
        found = self.find_contact(number)
        if not found:
            self.log(f"{number} is not on WhatsApp")
            self.back()
            return 404, {"status": "not_on_whatsapp"}
        row, name = found
        self.tap(row)
        chat = self.wait_for(lambda s: s.first(self.sel["message_entry"]),
                             self.cfg["screen_timeout"], "the chat to open")

        if skip_days > 0:
            last = self.last_exchange_date(chat)
            if last is not None:
                days_ago = (self.today() - last).days
                if days_ago < skip_days:
                    self.log(f"skipping {number}: last message {days_ago} day(s) ago")
                    return 409, {"status": "skipped", "reason": "recent_conversation",
                                 "contact_name": name,
                                 "last_message_date": last.isoformat(), "days_ago": days_ago}
            chat = self.screen()

        entry = chat.first(self.sel["message_entry"])
        if entry is None:
            raise ui_error("message box not found in the chat")
        self.tap(entry)
        self.type_text(message)

        chat = self.screen()
        entry = chat.first(self.sel["message_entry"])
        typed = entry.text if entry else ""
        if not typed.strip() or (message.isascii() and typed.strip() != message.strip()):
            self._clear_entry(len(message) + len(typed))
            raise ui_error(f"message was not typed correctly (box shows {typed!r}); nothing sent")

        send_button = chat.first(self.sel["send_button"])
        if send_button is None:
            self._clear_entry(len(message) + len(typed))
            raise ui_error("send button not found; nothing sent")
        self.tap(send_button)

        self.wait_for(lambda s: (lambda e: e is not None and e.text.strip() != typed.strip())(
                          s.first(self.sel["message_entry"])),
                      self.cfg["screen_timeout"], "the message to be sent")
        self.log(f"sent to {number} ({name})")
        return 200, {"status": "sent", "contact_name": name}

    def _clear_entry(self, count):
        """Best effort: delete the draft so nothing is left half-typed."""
        try:
            self.key("KEYCODE_MOVE_END", *(["KEYCODE_DEL"] * (count + 5)))
        except Exception:
            pass
