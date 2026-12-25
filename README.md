# WhatsApp ADB Sender

Sends one WhatsApp message per HTTP request from a real Android phone, driven over adb.
Full behaviour is specified in [REQUIREMENTS.md](REQUIREMENTS.md); the short API reference is [API.md](API.md).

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

If several phones are connected, choose the server's phone (repeat `--device` for more);
only these are used by default and kept awake:

```bash
python -m wa_sender serve --device R58M123ABC
```

A request can still use any other connected phone with `"device": "<serial>"`.

Web pages and browser extensions can call the API out of the box (all origins allowed).
To restrict it, e.g. to Safari extensions only:

```bash
python -m wa_sender serve --device R58M123ABC --cors-origin 'safari-web-extension://*'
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

## Desktop window and macOS app

Instead of the command line you can use a window: it lists the connected phones
(with model names), you select the one(s) to use, press **Start server**, and watch
the live log. Closing the window stops the server and restores the phones' settings.
It remembers the phone and port you used last.

```bash
python3 -m wa_sender gui
```

The window types by tapping the phone's Gboard keys, emoji included, unless you untick
**Type by tapping the phone's Gboard keyboard** (faster without). On the command line it is
off unless you add `--gboard`. In this mode Back, Home, deleting, opening and closing WhatsApp
are touches too: turn on swipe navigation and keep WhatsApp's icon on the first home screen
page. See REQUIREMENTS.md §10.

To get a real Mac app (Finder, Launchpad, Spotlight, Dock), build it once:

```bash
./macos/build_app.sh
```

This creates `~/Applications/WA Sender.app`. The app runs the code from this folder,
so after `git pull` just reopen it; rebuild only if you move the folder or change
Python/adb. If it says tkinter is missing (Homebrew Python), run the
`brew install python-tk@3.x` command it prints and build again. If the app
fails to start, it shows a dialog; details are in `logs/app_launcher.log`.

## Logging / debugging

Logging is always on and records every adb command (with its output), screen read,
tap, pause and decision. It goes to:

- the terminal;
- `logs/wa_sender.log` (rotated at 50 MB, 10 old files kept);
- memory, last 50 000 lines, readable while it runs:

```bash
curl "http://127.0.0.1:8765/logs?lines=300"
```

On any failure the screen layout and a screenshot are saved in `logs/debug/`.

Options go **before** the subcommand, e.g. `python -m wa_sender -q serve`:
`-q` shows only the steps in the terminal (file and `/logs` keep everything),
`--log-file` and `--debug-dir` change those locations.

## Keeping phones awake

While the server runs it keeps its phone(s) — the ones chosen at startup — screen on (and wakes it if it
turns off), then restores the phones' original screen settings when you stop it
with Ctrl+C. Turn off with `"keep_awake": false` in the config.

Some phones block adb from changing the screen timeout (the log says so):

- OnePlus/OPPO/Realme (ColorOS-based OxygenOS): Developer options > **Disable permission monitoring**
- Xiaomi/Redmi/POCO: Developer options > **USB debugging (Security settings)**
- Or by hand: Developer options > **Stay awake** on, and the longest screen timeout.

## Configuration

Pass `--config config.json` (before the subcommand) to override any default from
`wa_sender/config.py`, e.g.:

```json
{
  "port": 9000,
  "token": "change-me",
  "delay_min": 0.3,
  "delay_max": 0.8,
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
details still need to be checked on a real phone (REQUIREMENTS.md §13).
