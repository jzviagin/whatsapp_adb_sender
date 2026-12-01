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


class DevicePool:
    """Hands out one phone per request; each phone does one job at a time."""

    def __init__(self, config):
        self.cfg = config
        self._locks = {}
        self._guard = threading.Lock()

    def _lock(self, serial):
        with self._guard:
            return self._locks.setdefault(serial, threading.Lock())

    def online(self):
        devices = [s for s, state in list_devices(self.cfg["adb_path"]) if state == "device"]
        if self.cfg["devices"]:
            devices = [s for s in devices if s in self.cfg["devices"]]
        return devices

    def busy(self, serial):
        return self._lock(serial).locked()

    def acquire(self, wanted=None):
        """Return (serial, lock) of a free phone, waiting up to device_wait_seconds."""
        deadline = time.monotonic() + self.cfg["device_wait_seconds"]
        while True:
            online = self.online()
            if wanted and wanted not in online:
                raise SendError(503, "device_unavailable", f"phone {wanted} is not connected")
            if not online:
                raise SendError(503, "device_unavailable", "no phone connected")
            for serial in ([wanted] if wanted else online):
                lock = self._lock(serial)
                if lock.acquire(blocking=False):
                    return serial, lock
            if time.monotonic() >= deadline:
                raise SendError(503, "device_unavailable", "all phones are busy")
            time.sleep(0.3)


def make_handler(config, pool):
    class Handler(BaseHTTPRequestHandler):
        server_version = "wa-sender/1.0"

        def _reply(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self):
            token = config.get("token")
            if not token:
                return True
            if self.headers.get("Authorization", "") == f"Bearer {token}":
                return True
            self._reply(401, {"status": "error", "detail": "unauthorized"})
            return False

        def do_GET(self):
            if not self._authorized():
                return
            url = urlparse(self.path)
            if url.path == "/logs":
                try:
                    n = int(parse_qs(url.query).get("lines", ["500"])[0])
                except ValueError:
                    n = 500
                text = "\n".join(logs.buffer.tail(n) if logs.buffer else []) + "\n"
                data = text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path == "/health":
                return self._reply(200, {"status": "ok"})
            if self.path == "/devices":
                try:
                    devices = []
                    for serial, state in list_devices(config["adb_path"]):
                        item = {"serial": serial, "state": state, "busy": pool.busy(serial)}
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
            if not self._authorized():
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
        driver = WhatsAppDriver(Adb(serial, config["adb_path"]), config, serial=serial)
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


def serve(config):
    logs.setup_logging(config)
    pool = DevicePool(config)
    httpd = ThreadingHTTPServer((config["host"], config["port"]), make_handler(config, pool))
    logger.info("listening on http://%s:%s", config["host"], config["port"])

    def _terminate(signum, frame):
        raise KeyboardInterrupt
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _terminate)   # restore phone settings on `kill` too

    keep_awake = KeepAwake(config, pool) if config["keep_awake"] else None
    if keep_awake:
        keep_awake.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("stopping")
    finally:
        httpd.server_close()
        if keep_awake:
            keep_awake.stop()
        logger.info("stopped")
