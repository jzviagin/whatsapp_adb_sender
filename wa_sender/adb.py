"""Thin wrapper around the `adb` command-line tool."""

import logging
import shlex
import subprocess

logger = logging.getLogger("wa_sender.adb")


class AdbError(RuntimeError):
    pass


def list_devices(adb_path="adb", timeout=15):
    """Return [(serial, state)] for all phones adb can see."""
    try:
        out = subprocess.run([adb_path, "devices"], capture_output=True,
                             text=True, timeout=timeout).stdout
    except FileNotFoundError:
        raise AdbError(f"adb executable not found: {adb_path!r}")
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

    def run(self, *args, timeout=None):
        cmd = [self.adb_path] + (["-s", self.serial] if self.serial else []) + list(args)
        logger.debug("adb %s", " ".join(cmd[1:])[:300])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout or self.timeout)
        except FileNotFoundError:
            raise AdbError(f"adb executable not found: {self.adb_path!r}")
        except subprocess.TimeoutExpired:
            raise AdbError(f"adb command timed out: {' '.join(cmd)}")
        if proc.returncode != 0:
            raise AdbError(f"adb failed ({proc.returncode}): {' '.join(cmd)}: "
                           f"{proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout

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
        cmd = [self.adb_path] + (["-s", self.serial] if self.serial else []) + ["exec-out", "screencap", "-p"]
        proc = subprocess.run(cmd, capture_output=True, timeout=self.timeout)
        if proc.returncode != 0 or not proc.stdout:
            raise AdbError("screencap failed")
        return proc.stdout

    def tap(self, x, y):
        self.shell("input", "tap", int(x), int(y))

    def swipe(self, x1, y1, x2, y2, duration_ms=400):
        self.shell("input", "swipe", int(x1), int(y1), int(x2), int(y2), int(duration_ms))

    def keyevent(self, *keys):
        self.shell("input", "keyevent", *keys)
