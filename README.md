# WhatsApp ADB Sender

Sends one WhatsApp message per HTTP request from a real Android phone, driven over adb.
Full behaviour is specified in [REQUIREMENTS.md](REQUIREMENTS.md).

## Setup

1. Python 3.9+ (standard library only) and Android platform-tools (`adb`) on your PATH.
2. On each phone: enable USB debugging, authorise the computer, disable the screen lock
   (or keep it unlocked), log in to WhatsApp, set the phone language to English.
3. Optional, for Hebrew/emoji/multi-line messages: install
   [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard) on the phone.
4. Check the phone is visible:
   ```bash
   python -m wa_sender devices
   ```

## Run

Run these from the repository folder.

```bash
python -m wa_sender serve
```

```bash
curl -X POST localhost:8765/send -H 'Content-Type: application/json' -d '{"number": "+972501234567", "message": "Hi!", "skip_if_contacted_within_days": 7}'
```

Responses: `200 sent`, `409 skipped`, `404 not_on_whatsapp`, `503 device_unavailable`,
`504 timeout`, `400`/`500 error` (see REQUIREMENTS.md §3).

One-off send without the server:

```bash
python -m wa_sender send +972501234567 "Hi!" --skip-days 7
```

## Logging / debugging

Every step is logged to the terminal (taps, search results, date headers found,
scrolls, the decision). Global options go **before** the subcommand:

```bash
python -m wa_sender -v --log-file wa.log --debug-dir debug serve
```

- `-v` adds every screen read, pause and adb command.
- `--log-file` also writes the log to a file.
- `--debug-dir` saves the screen layout (`.xml`) and a screenshot (`.png`) whenever a request fails.

## Configuration

Pass `--config config.json` (before the subcommand) to override any default from
`wa_sender/config.py`, e.g.:

```json
{
  "port": 9000,
  "token": "change-me",
  "delay_min": 0.7,
  "delay_max": 1.6,
  "date_order": "DMY",
  "selectors": {
    "new_chat": [{"desc": "^new chat$"}]
  }
}
```

## When WhatsApp changes its screens

The program finds buttons and fields by reading the screen. If a step stops working,
open that screen on the phone and run:

```bash
python -m wa_sender dump
```

It prints every element's id / text / description; put the right one in the matching
`selectors` entry of your config file.

## Tests

```bash
python -m unittest
```

The tests run the whole flow against a simulated phone. Selectors and screen
details still need to be checked on a real phone (REQUIREMENTS.md §11).
