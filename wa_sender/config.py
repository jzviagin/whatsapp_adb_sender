"""Default configuration and loading of a JSON override file.

Selectors are lists of matchers; an element matches a selector if it matches ANY
matcher in the list. A matcher is a dict with any of:
  "id"    - exact resource-id ("{pkg}" is replaced by the WhatsApp package)
  "text"  - regex searched (case-insensitive) in the element's text
  "desc"  - regex searched (case-insensitive) in the element's content-desc
  "class" - exact class name
All keys given in one matcher must match.
"""

import copy
import json

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "token": None,                 # bearer token required when set
    "cors_origins": ["*"],         # browser origins allowed to call the API; "*" = any.
                                   # Restrict with serve --cors-origin ORIGIN (e.g. 'safari-web-extension://*')
    "adb_path": "adb",
    "devices": [],                 # server's phones (serve --device); empty = the only connected one
    "device_wait_seconds": 60,     # how long a request waits for a free phone

    "package": "com.whatsapp",
    "delay_min": 0.3,              # random wait between UI interactions (screen-reading time counts)
    "delay_max": 0.8,
    "key_press_min": 0.03,         # Gboard mode: how long a key is held down
    "key_press_max": 0.08,
    "keyboard_react": 0.07,        # Gboard mode: time for the keyboard to change after a key
    # extra random wait after a space / after punctuation or a new line / now and then after a space
    "word_pause_min": 0.05,
    "word_pause_max": 0.3,
    "sentence_pause_min": 0.2,
    "sentence_pause_max": 0.7,
    "thinking_pause_chance": 0.04,
    "thinking_pause_min": 0.6,
    "thinking_pause_max": 1.3,
    "key_delay_min": 0.03,         # random wait between typed characters (each character is
    "key_delay_max": 0.15,         # its own adb command, which adds its own time on top)
    "result_delay_min": 0.2,       # random wait between the search result appearing and tapping it
    "result_delay_max": 0.6,
    "poll_interval": 0.2,          # wait between screen reads
    "fast_screen_reading": True,   # run a small helper on the phone during a send (~0.1 s per
                                   # read); false = Android's own `uiautomator dump` (~3 s)
    "search_open_settle": 1.0,     # after the search box opens, before typing the number
    "no_results_retype_after": 2,  # "No results found" this long: retype the last digit
    "search_settle": 1.0,          # after typing the number, before looking at the results
    "not_found_settle": 5,         # "only Invite results" must still hold this long after typing
    "empty_chat_settle": 2,        # a chat without messages is looked at again after this
    "screen_timeout": 15,          # max wait for an expected screen
    "search_timeout": 8,           # max wait for search results
    # Scrolling up in a chat to find the newest date header. It keeps scrolling until a
    # header appears; it stops early only if the screen stops changing (top of the chat,
    # which would be a bug). max_scrolls is just a safety net against an endless loop.
    "max_scrolls": 100,
    "swipe_duration_ms": 1000,     # slow swipe, so the list does not fling past a header
    "swipe_fraction": 0.4,         # scroll ~40% of the screen height per swipe
    "home_attempts": 5,
    # package of the home screen app (regex); there WhatsApp is launched directly
    "launcher_package": "launcher|home",
    "whatsapp_label": "WhatsApp",  # name under WhatsApp's icon (Gboard mode taps it to open WhatsApp)
    "max_delete_swipes": 60,       # Gboard mode: swipes on the delete key to empty the message box
    "whatsapp_restarts": 3,        # if operating WhatsApp fails: force-stop it and start over (max times)
    "entry_placeholder": "message|type a message",   # grey text shown in an empty message box

    # Logging is always on: everything (every adb call, screen read, tap, pause...) goes
    # to the console, a rotating log file and an in-memory buffer served at GET /logs.
    "console_level": "DEBUG",      # INFO hides adb calls / screen reads on the console only
    "log_file": "logs/wa_sender.log",
    "log_file_max_mb": 50,         # rotate at 50 MB ...
    "log_file_backups": 10,        # ... keeping 10 old files (~550 MB in total)
    "log_buffer_lines": 50000,     # lines kept in memory for GET /logs
    "debug_dir": "logs/debug",     # on failure save screen layout + screenshot here (null = off)

    # While the server runs, keep phones' screens on (settings restored on stop).
    "keep_awake": True,
    "keep_awake_interval": 30,     # seconds between checks / wake-ups
    "keep_awake_state_file": "logs/keep_awake_state.json",   # original settings, for restore

    "text_input": "auto",          # auto | input | adbkeyboard | gboard
                                   # gboard = tap the keys of the on-screen keyboard, emoji too
    "typing_wake_interval": 5,     # seconds between Shift presses that keep the screen on (ADBKeyboard)
    "keyboard_switch_settle": 1.0, # after switching to ADBKeyboard, before typing
    "adbkeyboard_ime": "com.android.adbkeyboard/.AdbIME",

    "date_order": "DMY",           # how to read numeric dates like 03/04/2026 (DMY or MDY)
    "words": {
        "today": ["today"],
        "yesterday": ["yesterday"],
        "weekdays": ["monday", "tuesday", "wednesday", "thursday",
                     "friday", "saturday", "sunday"],
    },

    "selectors": {
        "chats_tab": [{"text": "^chats$"}, {"desc": "^chats"}],
        "new_chat": [{"desc": "^new chat$"}],
        "search_button": [{"desc": "^search$"}, {"id": "{pkg}:id/menuitem_search"}],
        "search_field": [{"id": "{pkg}:id/search_src_text"},
                         {"id": "{pkg}:id/search_input"}],
        "contact_row_name": [{"id": "{pkg}:id/contactpicker_row_name"}],
        "invite_header": [{"text": "^invite to whatsapp$"}],
        "invite_button": [{"text": "^invite$"}, {"id": "{pkg}:id/invite"}],
        # prompts WhatsApp may show before a chat opens; the matching button is tapped
        # ("Do you trust this person?" -> Continue to chat; disappearing messages -> OK)
        "chat_prompt_buttons": [{"text": "^continue to chat$"}, {"id": "{pkg}:id/ephemeral_nux_ok"}],
        # Rows in the New-chat list that look like contacts but are actions. Results end
        # where the first of these appears; they are never tapped as a contact.
        "action_rows": [{"text": "^share invite link$"}, {"text": "^contacts help$"},
                        {"text": "^invite (friends|to whatsapp)"}, {"text": "^new (group|contact|community)$"},
                        {"text": "^message yourself"}],
        "no_results": [{"text": "^no results"}],
        # WhatsApp couldn't run the search ("No internet connection" / "Something went wrong",
        # with a Try Again button): says nothing about the number
        "search_error": [{"id_re": r":id/error_contact_search_line1$"}, {"id_re": r":id/retry_button$"}],
        "search_error_text": [{"id_re": r":id/error_contact_search_line[12]$"}],
        "message_entry": [{"id": "{pkg}:id/entry"}],
        "send_button": [{"id": "{pkg}:id/send"}, {"desc": "^send$"}],
        "date_divider": [{"id": "{pkg}:id/conversation_row_date_divider"}],
        "message_time": [{"id": "{pkg}:id/date"}],
        "message_text": [{"id": "{pkg}:id/message_text"}],
        # the recent-apps overview (OnePlus/OPPO "Close all", stock "Clear all")
        "recents": [{"text": "^(close|clear) all$"}, {"id_re": "oplus_task|recents_view|:id/btn_clear$"}],
        "lock_screen": [{"id": "com.android.systemui:id/keyguard_root_view"},
                        {"id": "com.android.systemui:id/notification_panel"},
                        {"id": "com.android.systemui:id/lock_icon"},
                        {"id": "com.android.systemui:id/keyguard_bottom_area"}],
    },
}


def _merge(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict) and key != "selectors":
            _merge(base[key], value)
        elif key == "selectors" and isinstance(value, dict):
            base[key].update(value)   # replace whole selector lists individually
        else:
            base[key] = value
    return base


def load_config(path=None):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path:
        with open(path, encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    if cfg["delay_min"] > cfg["delay_max"]:
        raise ValueError("delay_min must be <= delay_max")
    for name in ("key_delay", "key_press", "word_pause", "sentence_pause", "thinking_pause"):
        if not 0 <= cfg[f"{name}_min"] <= cfg[f"{name}_max"]:
            raise ValueError(f"{name}_min must be >= 0 and <= {name}_max")
    if not 0 <= cfg["result_delay_min"] <= cfg["result_delay_max"]:
        raise ValueError("result_delay_min must be >= 0 and <= result_delay_max")
    return cfg
