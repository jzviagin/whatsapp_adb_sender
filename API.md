# wa_sender HTTP API (reference for agents)

Base URL: http://127.0.0.1:8765 (default; set with --host/--port or config).
The server's phone(s) are chosen when it starts (serve --device SERIAL, or the only
connected phone); requests use them unless they name another phone in "device".
All bodies are JSON (UTF-8). If a token is configured, send header
`Authorization: Bearer <token>` on every request, else 401 {"status":"error","detail":"unauthorized"}.
Unknown path -> 404 {"status":"error","detail":"not found"}.
Browsers: CORS is open to all origins by default (preflight OPTIONS answered). It can be
restricted at startup with serve --cors-origin ORIGIN (repeatable; trailing * = prefix,
e.g. 'safari-web-extension://*'); other origins then get 403.

## POST /send  — send one WhatsApp message from a connected Android phone

Request body:
  number                         string, required. Phone number; spaces, dashes, dots and
                                 parentheses are ignored; then must be optional "+" and
                                 6-15 digits. Searched in WhatsApp as given.
  message                        string, required, non-empty. Non-ASCII/newlines need the
                                 ADBKeyboard app on the phone (else 400).
  skip_if_contacted_within_days  integer >= 0, optional (default 0 = never skip).
                                 Skip if the chat's newest message (either direction) has
                                 days_ago < N (today = 0). 1 = skip if any message today.
  device                         string, optional. adb serial of the phone to use for this
                                 request only; may be any connected phone (see GET /devices).
                                 Default: a free one of the server's phones.

Example:
  {"number": "+972501234567", "message": "Hi!", "skip_if_contacted_within_days": 7, "device": "R58M123ABC"}

Responses (always JSON with "status"; "number" echoed; "device" present once a phone was chosen;
"whatsapp_restarts" = how many times WhatsApp was force-stopped and the attempt restarted, 0-3,
present once the phone was operated):
  200 {"status":"sent", "contact_name":"Dana", "number":"...", "device":"..."}
  409 {"status":"skipped", "reason":"recent_conversation", "contact_name":"Dana",
       "last_message_date":"2026-11-28", "days_ago":3, "number":"...", "device":"..."}
  404 {"status":"not_on_whatsapp", "number":"...", "device":"..."}
  400 {"status":"error", "detail":"<what is wrong with the input>", "number":"..."}
  503 {"status":"device_unavailable", "detail":"no phone connected | phone X is not connected |
       all phones are busy | phone is locked | WhatsApp on the phone couldn't search for the number
       (No internet connection ...) ...", "number":"..."}
       optional "reason": "search_failed" (WhatsApp showed its search error with Try Again, e.g. no internet)
  504 {"status":"timeout", "detail":"timed out waiting for <screen>", "number":"...", "device":"..."}
  500 {"status":"error", "detail":"...", "number":"...", "device":"..."}
       optional "reason": "last_message_date_not_found" | "last_message_date_unreadable"
       (skip check failed; nothing was sent)
       or "reason": "send_unconfirmed": Send WAS tapped but sending could not be confirmed;
       the message MAY have been sent. Do not resend automatically.

Rules for the caller:
  - Only 200 means the message was sent. Every other status means nothing was sent,
    except 500 with reason "send_unconfirmed" (may have been sent).
  - The server already retries internally: if operating WhatsApp fails it force-stops
    WhatsApp and starts over, up to 3 times. 500/504 are returned only after that.
  - 409 and 404 are final answers; do not retry. A chat that only holds WhatsApp notices
    (encryption / business notice) counts as no conversation.
  - 503 / 504 may be retried later. 400 needs the input fixed. 500 needs a human
    (check GET /logs).
  - A request takes roughly 10-60 s (random 0.7-1.6 s pause before every tap), longer for long
    messages (typed one character at a time), up to a
    few minutes when WhatsApp has to be restarted. Use a client timeout of at least 600 s.
  - Each phone sends one message at a time; a request for a busy phone waits up to
    60 s for it, then 503.

## GET /devices — connected phones

200 {"devices":[{"serial":"R58M123ABC", "state":"device", "busy":false, "server_device":true,
                 "whatsapp_installed":true}]}
  state is adb's state ("device" = usable; also "unauthorized", "offline").
  server_device = one of the server's default phones (chosen at startup, kept awake).
  An "error" field replaces whatsapp_installed if the phone could not be queried.
500 {"status":"error","detail":"..."} if adb itself fails.

## GET /logs?lines=N — recent log lines

200 text/plain, last N lines (default 500; 0 = whole in-memory buffer, up to 50 000 lines).
Includes every adb command and its output, taps, screen reads and decisions.

## GET /health

200 {"status":"ok"}  (server is up; says nothing about phones — use /devices)
