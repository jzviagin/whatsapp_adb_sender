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
    "adb_path": "adb",
    "devices": [],                 # restrict to these serials; empty = all connected
    "device_wait_seconds": 60,     # how long a request waits for a free phone

    "package": "com.whatsapp",
    "delay_min": 0.7,              # random wait before each UI interaction
    "delay_max": 1.6,
    "poll_interval": 0.5,          # how often the screen is re-read while waiting
    "screen_timeout": 15,          # max wait for an expected screen
    "search_timeout": 8,           # max wait for search results
    "max_scrolls": 3,              # scrolls up in a chat to find a date header
    "home_attempts": 5,

    "log_level": "INFO",           # DEBUG shows every screen read and pause
    "log_file": None,              # also write the log to this file
    "debug_dir": None,             # on failure save screen layout + screenshot here

    "text_input": "auto",          # auto | input | adbkeyboard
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
        "no_results": [{"text": "^no results"}],
        "message_entry": [{"id": "{pkg}:id/entry"}],
        "send_button": [{"id": "{pkg}:id/send"}, {"desc": "^send$"}],
        "date_divider": [{"id": "{pkg}:id/conversation_row_date_divider"}],
        "message_time": [{"id": "{pkg}:id/date"}],
        "message_text": [{"id": "{pkg}:id/message_text"}],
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
    return cfg
