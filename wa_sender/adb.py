"""Thin wrapper around the `adb` command-line tool. Every adb call is logged."""

import logging
import shlex
import subprocess
import time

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

    def dump_ui(self):
        """Return the XML of the elements currently on screen."""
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

    def keyevent(self, *keys):
        self.shell("input", "keyevent", *keys)
