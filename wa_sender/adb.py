"""Thin wrapper around the `adb` command-line tool. Every adb call is logged."""

import contextlib
import logging
import shlex
import subprocess
import time

from .screen_reader import JAR, PHONE_JAR, ReaderError, ScreenReader, TryAgain

logger = logging.getLogger("wa_sender.adb")

# How much of each command's output goes into the log (screen dumps are long).
LOG_OUTPUT_CHARS = 1000


class AdbError(RuntimeError):
    pass


def _show(data):
    if isinstance(data, bytes):
        return f"<{len(data)} bytes>"
    data = data.strip()
    if len(data) > LOG_OUTPUT_CHARS:
        return f"{data[:LOG_OUTPUT_CHARS]!r}... <{len(data)} chars total>"
    return repr(data)


def _exec(cmd, timeout, binary=False, device=None):
    """Run an adb command, logging the command, duration, exit code and output."""
    extra = {"device": device or "-"}
    logger.debug("adb> %s", " ".join(shlex.quote(c) for c in cmd), extra=extra)
    started = time.monotonic()
    try:
        if binary:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
    except FileNotFoundError:
        logger.error("adb< executable not found: %r", cmd[0], extra=extra)
        raise AdbError(f"adb executable not found: {cmd[0]!r}")
    except subprocess.TimeoutExpired:
        logger.error("adb< timed out after %ss", timeout, extra=extra)
        raise AdbError(f"adb command timed out: {' '.join(cmd)}")
    took = time.monotonic() - started
    stderr = proc.stderr.decode("utf-8", "replace") if binary else proc.stderr
    level = logging.DEBUG if proc.returncode == 0 else logging.ERROR
    logger.log(level, "adb< exit=%d %.2fs out=%s%s", proc.returncode, took, _show(proc.stdout),
               f" err={_show(stderr)}" if stderr.strip() else "", extra=extra)
    if proc.returncode != 0:
        # Keep the message short (no Java stack trace); the full output is logged above.
        lines = [l.strip() for l in (stderr.strip() or str(proc.stdout).strip()).splitlines()]
        summary = " | ".join(l for l in lines if l and not l.startswith("at "))[:500]
        raise AdbError(f"adb failed ({proc.returncode}): {' '.join(cmd)}: {summary}")
    return proc.stdout


def list_devices(adb_path="adb", timeout=15):
    """Return [(serial, state)] for all phones adb can see."""
    out = _exec([adb_path, "devices"], timeout)
    result = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            result.append((parts[0], parts[1]))
    return result


class Adb:
    def __init__(self, serial=None, adb_path="adb", timeout=30):
        self.serial = serial
        self.adb_path = adb_path
        self.timeout = timeout
        self.reader = None

    def _cmd(self, args):
        return [self.adb_path] + (["-s", self.serial] if self.serial else []) + list(args)

    def run(self, *args, timeout=None):
        return _exec(self._cmd(args), timeout or self.timeout, device=self.serial)

    def shell(self, *args):
        """Run a command on the phone; every argument is quoted for the phone's shell."""
        return self.run("shell", " ".join(shlex.quote(str(a)) for a in args))

    def is_package_installed(self, package):
        out = self.shell("pm", "list", "packages", package)
        return any(line.strip() == f"package:{package}" for line in out.splitlines())

    @contextlib.contextmanager
    def fast_screen_reading(self, enabled=True):
        """While open, dump_ui uses the helper on the phone; without it (or if it fails)
        the slower built-in `uiautomator dump`."""
        if enabled:
            started = time.monotonic()
            try:
                self.run("push", JAR, PHONE_JAR)
                self.reader = ScreenReader(self._cmd(["shell"]))
                logger.debug("fast screen reader started in %.2fs", time.monotonic() - started,
                             extra={"device": self.serial or "-"})
            except (AdbError, ReaderError, OSError) as e:
                logger.warning("fast screen reader not available, using the slower built-in one: %s",
                               e, extra={"device": self.serial or "-"})
        try:
            yield self
        finally:
            self._stop_reader()

    def _stop_reader(self):
        reader, self.reader = self.reader, None
        if reader:
            reader.close()

    def keyboard_ui(self):
        """XML of the on-screen keyboard's windows (only with the fast screen reader)."""
        return self._fast_dump("keys", idle_ms=50) if self.reader else None

    def _fast_dump(self, what="dump", idle_ms=None):
        extra = {"device": self.serial or "-"}
        for attempt in range(10):
            started = time.monotonic()
            try:
                xml = self.reader.read(what, idle_ms)
                logger.debug("fast screen read (%s) %.2fs, %d chars", what, time.monotonic() - started,
                             len(xml), extra=extra)
                return xml
            except ReaderError as e:
                if isinstance(e, TryAgain) and attempt < 9:
                    logger.debug("screen changed while reading it, reading again (%s)", e, extra=extra)
                    time.sleep(0.2)
                    continue
                if isinstance(e, TryAgain) and what == "keys":
                    return None         # no keyboard is showing; the reader itself is fine
                logger.warning("fast screen reader failed (%s); using the slower built-in one", e,
                               extra=extra)
                self._stop_reader()
                return None

    def dump_ui(self):
        """Return the XML of the elements currently on screen."""
        if self.reader:
            xml = self._fast_dump()
            if xml:
                return xml
        path = "/sdcard/wa_sender_dump.xml"
        self.shell("uiautomator", "dump", path)
        xml = self.run("exec-out", "cat", path)
        start = xml.find("<?xml")
        if start == -1:
            start = xml.find("<hierarchy")
        if start == -1:
            raise AdbError("uiautomator dump returned no XML")
        return xml[start:]

    def screenshot(self):
        """PNG bytes of the current screen."""
        png = _exec(self._cmd(["exec-out", "screencap", "-p"]), self.timeout,
                    binary=True, device=self.serial)
        if not png:
            raise AdbError("screencap returned nothing")
        return png

    def tap(self, x, y):
        self.shell("input", "tap", int(x), int(y))

    def swipe(self, x1, y1, x2, y2, duration_ms=400):
        self.shell("input", "swipe", int(x1), int(y1), int(x2), int(y2), int(duration_ms))

    def quick_tap(self, x, y, hold_ms=50):
        """A tap through the helper that is already running on the phone: `input tap` takes
        ~0.15 s to start. An error is raised, not retried: the tap may have happened."""
        if self.reader:
            self.reader.tap(x, y, hold_ms)
        else:
            self.tap(x, y)

    def drag(self, points, hold=0):
        """Touch the first point, move through the others, stay `hold` seconds, let go."""
        points = [(int(x), int(y)) for x, y in points]
        moves = [f"input motionevent MOVE {x} {y}" for x, y in points[1:]]
        (x, y), (x2, y2) = points[0], points[-1]
        self.shell("sh", "-c", "; ".join([f"input motionevent DOWN {x} {y}", *moves, f"sleep {hold}",
                                          f"input motionevent UP {x2} {y2}"]))

    def keyevent(self, *keys):
        self.shell("input", "keyevent", *keys)
