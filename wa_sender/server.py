"""Local HTTP API: POST /send, GET /devices, GET /health."""

import json
import logging
import signal
import threading
import time
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import logs
from .adb import Adb, AdbError, list_devices
from .keepawake import KeepAwake
from .whatsapp import SendError, WhatsAppDriver

logger = logging.getLogger("wa_sender.http")


class DeviceSelectionError(Exception):
    pass


def resolve_devices(config):
    """Decide at startup which phone(s) the server uses by default (config["devices"]).

    Given explicitly (--device / config) -> used as is. Otherwise exactly one connected
    phone is required, and it is chosen; zero or several connected phones is an error.
    """
    connected = [s for s, state in list_devices(config["adb_path"]) if state == "device"]
    if config["devices"]:
        missing = [d for d in config["devices"] if d not in connected]
        if missing:
            logger.warning("selected phone(s) not connected yet: %s (connected: %s)",
                           ", ".join(missing), ", ".join(connected) or "none")
    elif len(connected) == 1:
        config["devices"] = connected
        logger.info("one phone connected, using it: %s", connected[0])
    elif not connected:
        raise DeviceSelectionError("no phone connected; connect one or choose with --device SERIAL")
    else:
        raise DeviceSelectionError("several phones connected (%s); choose with --device SERIAL "
                                   "(can be given more than once)" % ", ".join(connected))
    logger.info("server phone(s): %s", ", ".join(config["devices"]))
    return config["devices"]


class DevicePool:
    """Hands out one phone per request; each phone does one job at a time.

    The server's phones (config["devices"]) are used by default and kept awake.
    A request may name any other connected phone with "device".
    """

    def __init__(self, config):
        self.cfg = config
        self._locks = {}
        self._guard = threading.Lock()

    def _lock(self, serial):
        with self._guard:
            return self._locks.setdefault(serial, threading.Lock())

    def connected(self):
        """All phones adb can use right now."""
        return [s for s, state in list_devices(self.cfg["adb_path"]) if state == "device"]

    def online(self):
        """The server's own phones that are connected right now."""
        return [s for s in self.connected() if s in self.cfg["devices"]]

    def busy(self, serial):
        return self._lock(serial).locked()

    def acquire(self, wanted=None):
        """Return (serial, lock) of a free phone, waiting up to device_wait_seconds."""
        deadline = time.monotonic() + self.cfg["device_wait_seconds"]
        while True:
            if wanted:
                if wanted not in self.connected():
                    raise SendError(503, "device_unavailable", f"phone {wanted} is not connected")
                candidates = [wanted]
            else:
                candidates = self.online()
                if not candidates:
                    raise SendError(503, "device_unavailable", "the server's phone(s) %s not connected"
                                    % ", ".join(self.cfg["devices"]))
            for serial in candidates:
                lock = self._lock(serial)
                if lock.acquire(blocking=False):
                    return serial, lock
            if time.monotonic() >= deadline:
                raise SendError(503, "device_unavailable", "all phones are busy")
            time.sleep(0.3)


def origin_allowed(config, origin):
    """Exact origins, "*" for any, or a prefix ending in "*" (e.g. safari-web-extension://*)."""
    for allowed in config.get("cors_origins") or []:
        if allowed == "*" or allowed == origin:
            return True
        if allowed.endswith("*") and origin.startswith(allowed[:-1]):
            return True
    return False


def make_handler(config, pool):
    class Handler(BaseHTTPRequestHandler):
        server_version = "wa-sender/1.0"

        def _cors_headers(self):
            origin = self.headers.get("Origin")
            if origin and origin_allowed(config, origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _send(self, code, data, content_type):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self._cors_headers()
            self.end_headers()
            self.wfile.write(data)

        def _reply(self, code, body):
            self._send(code, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _origin_ok(self):
            """Browsers send Origin on cross-site requests: only allowed origins may call us.

            Without this, any web page could POST to /send (e.g. as text/plain, which
            needs no preflight) and send messages from the phone.
            """
            origin = self.headers.get("Origin")
            if origin is None or origin_allowed(config, origin):
                return True
            suggestion = origin
            if origin.startswith(("safari-web-extension://", "chrome-extension://", "moz-extension://")):
                # Safari gives extensions a new random id on every launch: allow the scheme.
                suggestion = origin.split("://")[0] + "://*"
            logger.warning("rejected %s %s from browser origin %r; to allow it restart the "
                           "server with:  --cors-origin '%s'", self.command, self.path, origin, suggestion)
            self._reply(403, {"status": "error", "detail": f"origin {origin} not allowed"})
            return False

        def do_OPTIONS(self):
            if not self._origin_ok():
                return
            self.send_response(204)
            self._cors_headers()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers",
                             self.headers.get("Access-Control-Request-Headers")
                             or "Content-Type, Authorization")
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _authorized(self):
            token = config.get("token")
            if not token:
                return True
            if self.headers.get("Authorization", "") == f"Bearer {token}":
                return True
            self._reply(401, {"status": "error", "detail": "unauthorized"})
            return False

        def do_GET(self):
            if not self._origin_ok() or not self._authorized():
                return
            url = urlparse(self.path)
            if url.path == "/logs":
                try:
                    n = int(parse_qs(url.query).get("lines", ["500"])[0])
                except ValueError:
                    n = 500
                text = "\n".join(logs.buffer.tail(n) if logs.buffer else []) + "\n"
                return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")
            if self.path == "/health":
                return self._reply(200, {"status": "ok"})
            if self.path == "/devices":
                try:
                    devices = []
                    for serial, state in list_devices(config["adb_path"]):
                        item = {"serial": serial, "state": state, "busy": pool.busy(serial),
                                "server_device": serial in config["devices"]}
                        if state == "device":
                            try:
                                item["whatsapp_installed"] = Adb(serial, config["adb_path"]) \
                                    .is_package_installed(config["package"])
                            except AdbError as e:
                                item["error"] = str(e)
                        devices.append(item)
                    return self._reply(200, {"devices": devices})
                except AdbError as e:
                    return self._reply(500, {"status": "error", "detail": str(e)})
            self._reply(404, {"status": "error", "detail": "not found"})

        def do_POST(self):
            if not self._origin_ok() or not self._authorized():
                return
            if self.path != "/send":
                return self._reply(404, {"status": "error", "detail": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, UnicodeDecodeError):
                return self._reply(400, {"status": "error", "detail": "body must be a JSON object"})

            logger.info("POST /send %s", json.dumps(
                {k: v for k, v in body.items() if k != "message"}, ensure_ascii=False))
            code, result = handle_send(config, pool, body)
            logger.info("response %d %s", code, json.dumps(result, ensure_ascii=False))
            self._reply(code, result)

        def log_message(self, fmt, *args):
            logger.debug("%s %s", self.address_string(), fmt % args)

    return Handler


def handle_send(config, pool, body):
    number = body.get("number")
    base = {"number": number}
    serial = None
    lock = None
    try:
        if not number or not body.get("message"):
            raise SendError(400, "error", "'number' and 'message' are required")
        serial, lock = pool.acquire(body.get("device"))
        base["device"] = serial
        adb = Adb(serial, config["adb_path"])
        with adb.fast_screen_reading(config["fast_screen_reading"]):
            driver = WhatsAppDriver(adb, config, serial=serial)
            code, result = driver.send(number, body["message"],
                                       body.get("skip_if_contacted_within_days", 0))
        return code, {**result, **base}
    except SendError as e:
        return e.http_status, {"status": e.status, **e.extra, "detail": e.detail, **base}
    except AdbError as e:
        logger.error("adb error: %s", e)
        return 500, {"status": "error", "detail": str(e), **base}
    except Exception as e:  # keep the server alive on unexpected bugs
        logger.exception("internal error")
        return 500, {"status": "error", "detail": f"internal error: {e}", **base}
    finally:
        if lock:
            lock.release()


class ApiServer:
    """The HTTP API plus keep-awake, startable and stoppable from any thread (CLI or GUI)."""

    def __init__(self, config):
        logs.setup_logging(config)
        self.config = config
        self.pool = DevicePool(config)
        # Binding happens here, so a busy port raises OSError before anything starts.
        self.httpd = ThreadingHTTPServer((config["host"], config["port"]), make_handler(config, self.pool))
        self.keep_awake = KeepAwake(config, self.pool) if config["keep_awake"] else None
        self._thread = None

    @property
    def url(self):
        return f"http://{self.config['host']}:{self.config['port']}"

    def start(self):
        logger.info("listening on %s, phone(s): %s", self.url, ", ".join(self.config["devices"]))
        logger.info("browser origins allowed: %s",
                    ", ".join(self.config.get("cors_origins") or []) or "none")
        if self.keep_awake:
            self.keep_awake.start()
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="http", daemon=True)
        self._thread.start()

    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def stop(self):
        logger.info("stopping")
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.keep_awake:
            self.keep_awake.stop()
        logger.info("stopped")


def serve(config):
    """Run until Ctrl+C / SIGTERM (command line)."""
    server = ApiServer(config)

    def _terminate(signum, frame):
        raise KeyboardInterrupt
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _terminate)   # restore phone settings on `kill` too

    server.start()
    try:
        while server.running():
            server._thread.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
