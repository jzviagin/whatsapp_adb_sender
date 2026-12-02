"""Always-on logging: console, rotating log file and an in-memory buffer (GET /logs)."""

import collections
import logging
import logging.handlers
import os
import sys
import threading

FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-5s [%(device)s] %(name)s: %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"


class _DeviceDefault(logging.Filter):
    def filter(self, record):
        if not hasattr(record, "device"):
            record.device = "-"
        return True


class MemoryBuffer(logging.Handler):
    """Keeps the last N formatted log lines in memory."""

    def __init__(self, capacity):
        super().__init__(logging.DEBUG)
        self.lines = collections.deque(maxlen=capacity)
        self.count = 0                     # total lines ever added
        self._guard = threading.Lock()

    def emit(self, record):
        try:
            line = self.format(record)
        except Exception:
            self.handleError(record)
            return
        with self._guard:
            self.lines.append(line)
            self.count += 1

    def since(self, seen):
        """Lines added after `seen` total lines. Returns (new_total, lines)."""
        with self._guard:
            new = self.count - seen
            items = list(self.lines)[-new:] if new > 0 else []
            return self.count, items

    def tail(self, n):
        with self._guard:
            items = list(self.lines)
        return items[-n:] if n else items


buffer = None


def setup_logging(cfg):
    """Log everything (DEBUG, incl. every adb call) to console, file and memory."""
    global buffer
    root = logging.getLogger("wa_sender")
    if getattr(root, "_wa_configured", False):
        return
    root.setLevel(logging.DEBUG)
    root.propagate = False
    fmt = logging.Formatter(FORMAT, DATEFMT)

    handlers = []
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(getattr(logging, str(cfg.get("console_level", "DEBUG")).upper(), logging.DEBUG))
    handlers.append(console)

    if cfg.get("log_file"):
        folder = os.path.dirname(os.path.abspath(cfg["log_file"]))
        os.makedirs(folder, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            cfg["log_file"], maxBytes=int(cfg["log_file_max_mb"] * 1024 * 1024),
            backupCount=cfg["log_file_backups"], encoding="utf-8"))

    buffer = MemoryBuffer(cfg["log_buffer_lines"])
    handlers.append(buffer)

    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(_DeviceDefault())
        root.addHandler(h)
    root._wa_configured = True
    root.info("logging to console%s and memory buffer (%d lines)",
              f", {os.path.abspath(cfg['log_file'])}" if cfg.get("log_file") else "",
              cfg["log_buffer_lines"])
