# WhatsApp ADB Sender — Requirements

A local program that sends a single WhatsApp message from a real Android phone,
driven over `adb`, triggered by a local HTTP request.

## 1. Scope

- One request = one message to one phone number. No bulk/broadcast features.
- Runs on the user's own computer; phones are connected via USB or adb over Wi-Fi.
- Uses the real WhatsApp app on the phone (`com.whatsapp`; `com.whatsapp.w4b`
  configurable). No WhatsApp API, no deep links (`api.whatsapp.com/send`), no
  WhatsApp Web.

## 2. Input — HTTP API

- Local HTTP server, default bind `127.0.0.1:8765` (configurable).
- Optional bearer token (`Authorization: Bearer <token>`) when configured.
- Browser access (CORS): all origins are allowed by default (`"cors_origins": ["*"]`);
  preflight `OPTIONS` is answered (incl. Private Network Access). Optionally restrict
  with `serve --cors-origin ORIGIN` (repeatable, trailing `*` = prefix); requests with
  any other `Origin` header then get 403.

### `POST /send`

```json
{
  "number": "+972501234567",
  "message": "Hi!",
  "skip_if_contacted_within_days": 7,
  "device": "R58M123ABC"
}
```

| Field | Required | Meaning |
|---|---|---|
| `number` | yes | Phone number. Spaces, dashes, dots and parentheses are stripped; must then be an optional `+` followed by 6–15 digits. It is typed into WhatsApp's search box as given. |
| `message` | yes | Text to send (non-empty). |
| `skip_if_contacted_within_days` | no | If > 0 and the chat's most recent message (either direction) is less than this many days old, do **not** send. `days_ago` is counted in calendar days (today = 0), skip when `days_ago < N`. So `1` = skip if there was a message today; `7` = today or the previous 6 days. Missing / 0 = never skip. |
| `device` | no | adb serial of the phone to use for this request only; may be any connected phone. If omitted, a free one of the server's phones (§9) is used. |

### `GET /devices`
Lists connected phones, their adb state, whether WhatsApp is installed and whether
the phone is currently busy.

### `GET /logs?lines=N`
Returns the last N log lines (default 500, 0 = whole buffer) as plain text.

### `GET /health`
Returns `{"status": "ok"}`.

## 3. Output — HTTP responses

| Result | HTTP | Body (plus `device`, `number`) |
|---|---|---|
| Message sent | 200 | `{"status": "sent", "contact_name": "..."}` |
| Skipped, recent exchange | 409 | `{"status": "skipped", "reason": "recent_conversation", "last_message_date": "2026-11-28", "days_ago": 3}` |
| Number not on WhatsApp | 404 | `{"status": "not_on_whatsapp"}` |
| No phone connected / all busy / phone locked | 503 | `{"status": "device_unavailable", "detail": "..."}` |
| Expected screen did not appear in time | 504 | `{"status": "timeout", "detail": "..."}` |
| Bad input | 400 | `{"status": "error", "detail": "..."}` |
| Unexpected screen / adb failure | 500 | `{"status": "error", "detail": "..."}` |
| Last message date could not be found / read | 500 | `{"status": "error", "reason": "last_message_date_not_found" \| "last_message_date_unreadable", "detail": "..."}` — nothing is sent |

## 4. Flow on the phone

All decisions are made by **reading the screen** (`uiautomator dump` → XML of the
on-screen elements). Taps use the coordinates of the element found on screen, so
the flow works on any screen size/resolution without hard-coded positions.

During a send the screen is read by a small helper on the phone (`phone_helper/`, built
into `wa_sender/screen_reader.jar`), which runs the same Android code but stays running:
about 0.1 s per read instead of about 3 s. It is copied to `/data/local/tmp`, needs no
installation, opens no network port and ends with the send. If it cannot run, the
program falls back to `uiautomator dump`. `"fast_screen_reading": false` turns it off.

1. Wake the screen. If the lock screen is showing → `device_unavailable` (adb cannot unlock).
2. Bring WhatsApp to its home screen (Chats tab). Press Back / relaunch if it is
   on another screen. If another app is in front: on the recent-apps screen press
   Home; on the home screen launch WhatsApp directly; otherwise Back + Home first.
   WhatsApp is launched with `am start -n` on its launch activity (monkey as fallback).
   In Gboard mode all of this is done by touch instead (§10).
3. Tap **New chat**, tap **Search**, type the number.
4. Read the search results:
   - a matching contact listed as a WhatsApp contact → on WhatsApp;
   - only matches under "Invite to WhatsApp", or no matches → `not_on_whatsapp`;
   - "No results found" can show while WhatsApp is still looking the number up; it is
     never treated as a contact. If it stays, WhatsApp is restarted and the search
     redone once; still "No results" → `not_on_whatsapp`;
   - `not_on_whatsapp` is only answered while the search screen is still showing. If
     WhatsApp was closed or replaced during the search, that is a WhatsApp failure
     (restart, see 4a), never `not_on_whatsapp`.
5. Tap the contact to open the chat. Prompts WhatsApp shows first are accepted:
   "Do you trust this person?" → **Continue to chat**; "Disappearing messages are on
   in this chat" → **OK**.
6. If `skip_if_contacted_within_days` > 0: **read the chat screen** to find out if
   a conversation exists and when it was last active:
   - no message bubbles → no previous conversation. A date header with only a
     WhatsApp notice under it ("Messages and calls are end-to-end encrypted",
     "This business uses a secure service from Meta…") is **not** a conversation;
   - otherwise the bottom-most date header above the newest message ("Today",
     "Yesterday", weekday name, or a date) is the date of the last exchange. Headers are found by the
     `date_divider` selector, or, if that finds none, by any centred WhatsApp
     text that reads as a date and is not part of a message;
   - every day's messages start with a date header, so if none is above the newest
     message, keep scrolling up until a new one appears (headers already seen with
     no message under them are ignored). Swipes are slow and under half a screen so
     the list never flings past a header. If a scroll no longer changes the screen
     (top of chat) without a header, that is a bug → `last_message_date_not_found`
     error, nothing sent. `max_scrolls` (default 100) is only a safety net against
     an endless loop;
   - an unreadable date header → error (never guess).
   If the last exchange is too recent → `skipped` (nothing typed, no draft left).
7. Tap the message box, type the message, verify that the box shows exactly the message
   (any language; only white space may differ), tap **Send**. Otherwise clear the box and
   treat it as a WhatsApp failure (§4a); nothing is sent.
8. Confirm the message box was cleared → `sent`.
9. Leave the chat (Back) right after sending, and also after a skip. Best effort:
   failing to leave does not change the result.

## 4a. Recovering from WhatsApp failures

- If operating WhatsApp fails (an expected screen does not appear in time, an expected
  element is missing, the chat date header cannot be found…), the attempt is
  abandoned, WhatsApp is force-stopped (`am force-stop`) and the whole flow starts
  over from step 1. Up to `whatsapp_restarts` (default **3**) restarts; then the
  error is returned with `"whatsapp_restarts": 3`.
- Never retried once **Send** has been tapped (a retry could send the message twice).
  If sending cannot be confirmed after the tap: 500 `"reason": "send_unconfirmed"`.
- Not retried: bad input (400), locked/unavailable phone (503), adb failures.
- Before typing, any text already in the message box (e.g. a draft kept by WhatsApp
  from an earlier attempt) is cleared; the grey placeholder ("Message") is ignored.
- Every response from an operated phone includes `"whatsapp_restarts": N`.

## 5. Human-like pacing

- Before **every UI interaction** (tap, typing, key press, swipe, app launch)
  wait a random time uniformly distributed between **0.3 and 0.8 seconds**
  (configurable `delay_min` / `delay_max`), measured from the end of the previous
  interaction: time spent reading the screen in between counts towards it.
- All text (phone number and message) is typed **one character at a time**, with a very
  short random wait between characters: **0.03–0.15 seconds** (configurable
  `key_delay_min` / `key_delay_max`), plus 0.05–0.3 s after a space (`word_pause_*`), 0.2–0.7 s
  after punctuation or a new line (`sentence_pause_*`) and, after 4% of spaces, 0.6–1.3 s
  (`thinking_pause_*`). Gboard keys are tapped through the phone helper (little extra time) and
  held 0.03–0.08 s (`key_press_*`); without Gboard mode each character is its own adb command,
  which adds ~0.15 s. The 0.3–0.8 s wait applies once, before the first character.
- The search result is tapped as soon as it is seen, after a slight random wait of
  **0.2–0.6 seconds** (configurable `result_delay_min` / `result_delay_max`), if it is the
  only WhatsApp contact listed and the search box shows the full number. Otherwise, since
  WhatsApp searches while the number is being typed, results are used only once two reads
  in a row list the same ones. A search box showing a different number is a WhatsApp
  failure (§4a).
- The number search is given time: typing starts 1 s after the search box opens
  (`search_open_settle`) and results are looked at 1 s after typing (`search_settle`). If
  "No results found" stays for 2 s (`no_results_retype_after`), the last digit is deleted
  and retyped, which makes WhatsApp search again without a restart. Further, "only Invite results" must still hold 5 s after typing
  (`not_found_settle`) before answering `not_on_whatsapp`. A chat that shows no messages
  is looked at again after 2 s (`empty_chat_settle`) before it counts as no conversation.
- Reading the screen is not an interaction and polls at a fixed interval.

## 6. Logging and debugging

- Logging is **always on** and records everything: every adb command (with exit
  code, duration and output), every screen read and what was recognised on it,
  every tap (what and where), typing, pause, search result, date header, scroll,
  decision and HTTP request/response. Lines carry a millisecond timestamp and the
  phone serial.
- Destinations, all at full detail:
  - console (`-q` / `"console_level": "INFO"` hides the adb/screen detail on the console only);
  - rotating file `logs/wa_sender.log` (50 MB × 10 files; `--log-file`, `log_file_*` config);
  - in-memory buffer of the last 50 000 lines, served at `GET /logs?lines=N`.
- On any failure the last screen layout (XML) and a screenshot (PNG) are saved
  to `logs/debug/` (`--debug-dir` / `"debug_dir"`; `null` turns it off).

## 7. Keeping phones awake

- While the server runs (`"keep_awake": true`, default), each of the **server's phones**
  (§9, chosen at startup) is kept
  awake: "Stay awake while charging" on (`svc power stayon true`) and the screen
  timeout set to the maximum (works without charging, e.g. adb over Wi-Fi).
- Every `keep_awake_interval` (30 s) the server checks each phone; if its screen is off
  and it is not in the middle of a send, it is woken. A server phone that connects
  later is picked up automatically. Phones used only via a request's `device`
  override are not kept awake (each send still wakes the screen at its start).
- Each setting is applied on its own: if the phone blocks one (`WRITE_SETTINGS`
  SecurityException, e.g. ColorOS-based OnePlus/OPPO/Realme without "Disable
  permission monitoring", or Xiaomi without "USB debugging (Security settings)"), the other is still applied, one clear warning is logged with
  the fix, and it is not retried every interval (only when the phone reconnects).
- The original values are saved to `logs/keep_awake_state.json` before being changed;
  only settings that were actually changed are restored: when the server stops
  (Ctrl+C or SIGTERM) for every connected phone, and at startup for connected phones
  that are no longer server phones (left over from an earlier run). Phones not
  connected at that moment keep their saved values until a later run.
- This does not unlock a phone: the screen lock must still be disabled.

## 8. Desktop window and macOS app

- `python -m wa_sender gui` opens a window (tkinter, no extra dependencies):
  list of connected phones with model and adb state (Refresh), multi-select, port,
  Start/Stop server, status line, live log (last 5 000 lines) and a button that
  opens `GET /logs` in the browser.
- Starting uses the selected phones as the server's phones (§9); the selection and
  port are remembered in `logs/gui.json` and preselected next time (a single
  connected phone is preselected automatically).
- Closing the window stops the server and restores phone settings first.
- `macos/build_app.sh [dest folder]` builds `WA Sender.app` (default in
  `~/Applications`) that runs the window with the detected Python and adb (absolute
  paths, since Finder apps do not get the shell PATH) from the repository folder.
  It checks for tkinter and adb and prints the fix if missing. Start-up errors are
  shown in a dialog; console output goes to `logs/app_launcher.log`.

## 9. Multiple phones

- Phones are addressed by adb serial (`adb -s <serial>`).
- The **server's phones** are decided when the server starts:
  `serve --device SERIAL` (repeatable) or `"devices"` in the config. If none is given
  and exactly one phone is connected, that one is used; with zero or several connected
  phones the server refuses to start and lists the connected serials.
- Requests use the server's phones by default (first free one) and may override with
  `device` (any connected phone, for that request only).
- Each phone processes one message at a time (per-phone lock); different phones
  work in parallel.
- No per-device calibration is needed since all positions come from the screen read.

## 10. Text input

- Plain ASCII without newlines: typed with `adb shell input text`.
- Anything else (Hebrew, emoji, newlines…): requires the **ADBKeyboard** app
  (`com.android.adbkeyboard`) installed on the phone; the program switches to it
  once for the whole text and restores the previous keyboard afterwards. Accented letters
  and multi-part emoji are typed as one character. If it is missing the
  request fails with a clear error before anything is typed.

While typing through ADBKeyboard, Shift is pressed every 5 s (`typing_wake_interval`): it
types nothing but keeps the screen on, without which characters of a long message get lost.

### Gboard mode (`"text_input": "gboard"`, `--gboard`, or the checkbox in the window, on by default there)

- Everything, the phone number too, is typed by tapping the keys of Gboard. Keys are found
  by reading the keyboard, switching language / symbols page / shift as needed; the
  languages used must be added in Gboard.
- Emoji are picked in Gboard's emoji panel: recent ones, else by category and scrolling down
  (`wa_sender/gboard_emoji.json` holds the panel's order); skin tones by long press. Only a
  cell whose label is exactly that emoji is tapped, never the stickers.
- New lines: the Enter key, only if it is labelled "Enter" (if WhatsApp is set to "Enter is
  send" it is labelled "Send" and never tapped). Characters such as – and → by long press.
- Last resort: a single character Gboard still does not offer on a second look (e.g. 👨‍👩‍👧)
  goes through ADBKeyboard; the rest of the message does not.
- Everything else is a simulated touch too (`wa_sender/touch.py`): Back is a swipe from the left
  edge, Home a swipe up, WhatsApp is opened by tapping its icon on the first home screen page
  (`whatsapp_label`; missing there → 503) and closed for a restart by swiping it away in the
  recent apps. Text is deleted with Gboard's delete key (sliding left from it for many characters).
- Not touches: waking the screen (only if it is off), selecting Gboard, reading the screen,
  keep-awake settings. `am force-stop` is used only if swiping WhatsApp away failed 3 times.
  Without swipe navigation on the phone, Back/Home are key events and restarts force-stop.
- Before typing, the phone is switched to Gboard if another keyboard is selected (a run that
  was cut off can leave ADBKeyboard selected), and the box is tapped again if no keyboard shows.
- A whole text is never typed another way. If Gboard fails, or the box does not show exactly
  the message (e.g. autocorrect), the box is cleared and the send is retried with Gboard after
  a WhatsApp restart, then reported as an error. Needs the fast screen reader.

## 11. Phone prerequisites

- USB debugging enabled and the computer authorised.
- Screen lock disabled (the server keeps the screen on, but cannot unlock it).
- So adb may change the screen timeout: OnePlus/OPPO/Realme (ColorOS-based) enable
  Developer options > "Disable permission monitoring"; Xiaomi/Redmi/POCO enable
  Developer options > "USB debugging (Security settings)". Otherwise turn on
  Developer options > "Stay awake" and pick the longest screen timeout by hand.
- WhatsApp logged in.
- Phone language set to the language the date parser is configured for (English by default).
- ADBKeyboard installed if non-ASCII messages are needed.

## 12. Configuration

JSON file (`--config config.json`) merged over defaults: server host/port/token,
WhatsApp package, delays, timeouts, logging, max scrolls, date words and day/month order,
text input mode and all **screen element selectors** (resource ids / texts /
content descriptions), so a WhatsApp UI change can be fixed without code changes.
`python -m wa_sender dump` saves the current screen's elements to help update them.

## 13. Known risks / to verify on a real phone

- WhatsApp resource ids and labels change between versions → selectors are configurable.
- Searching for a number that is **not saved in contacts**: recent WhatsApp versions
  list it in New-chat search if it is on WhatsApp; must be verified per version.
- Search matches the number as stored in contacts; local vs international formats
  may not match (e.g. `050…` vs `+97250…`).
- Date headers are localised; only the configured language is parsed.
- WhatsApp's terms prohibit automated/bulk messaging. This tool is for low-volume
  messages to people who know the sender; volume or unsolicited messaging risks a ban.
