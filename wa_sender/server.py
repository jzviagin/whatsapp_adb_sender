"""Local HTTP API: POST /send, GET /devices, GET /health."""

import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .adb import Adb, AdbError, list_devices
from .whatsapp import SendError, WhatsAppDriver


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

            code, result = handle_send(config, pool, body, log=self.log_message)
            self._reply(code, result)

        def log_message(self, fmt, *args):
            print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    return Handler


def handle_send(config, pool, body, log=print):
    number = body.get("number")
    base = {"number": number}
    serial = None
    lock = None
    try:
        if not number or not body.get("message"):
            raise SendError(400, "error", "'number' and 'message' are required")
        serial, lock = pool.acquire(body.get("device"))
        base["device"] = serial
        driver = WhatsAppDriver(Adb(serial, config["adb_path"]), config,
                                log=lambda m: log("%s", f"[{serial}] {m}"))
        code, result = driver.send(number, body["message"],
                                   body.get("skip_if_contacted_within_days", 0))
        return code, {**result, **base}
    except SendError as e:
        return e.http_status, {"status": e.status, "detail": e.detail, **base}
    except AdbError as e:
        return 500, {"status": "error", "detail": str(e), **base}
    except Exception as e:  # keep the server alive on unexpected bugs
        traceback.print_exc()
        return 500, {"status": "error", "detail": f"internal error: {e}", **base}
    finally:
        if lock:
            lock.release()


def serve(config):
    pool = DevicePool(config)
    httpd = ThreadingHTTPServer((config["host"], config["port"]), make_handler(config, pool))
    print(f"wa-sender listening on http://{config['host']}:{config['port']}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
