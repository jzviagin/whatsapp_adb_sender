"""Fast screen reading: keeps a small helper running on the phone during a send.

`uiautomator dump` takes almost 3 s per read, mostly start-up. The helper
(phone_helper/ScreenReader.java, built into screen_reader.jar) runs the same Android code
but stays running, so a read takes a fraction of a second. It is copied to the phone's
temp folder, talks only over the adb connection (no network port) and ends with it.
"""

import os
import select
import subprocess
import time

JAR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screen_reader.jar")
PHONE_JAR = "/data/local/tmp/wa_screen_reader.jar"
PHONE_XML = "/data/local/tmp/wa_screen.xml"


class ReaderError(RuntimeError):
    pass


class TryAgain(ReaderError):
    """This read failed (typically the screen changed under it); the helper is fine."""


class ScreenReader:
    def __init__(self, shell_cmd, idle_ms=300, idle_timeout_ms=3000, start_timeout=10):
        """shell_cmd: the adb command line up to and including `shell`."""
        self.idle_ms = idle_ms
        self.idle_timeout_ms = idle_timeout_ms
        self.read_timeout = idle_timeout_ms / 1000 + 7
        self.buffer = b""
        self.proc = subprocess.Popen(
            shell_cmd + ["-T", f"CLASSPATH={PHONE_JAR}:/system/framework/uiautomator.jar "
                               f"exec app_process / ScreenReader {PHONE_XML} 2>/dev/null"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        try:
            line = self._line(time.monotonic() + start_timeout)
            if line != "READY":
                raise ReaderError(line)
        except BaseException:
            self.close()
            raise

    def _more(self, deadline):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
            raise ReaderError("no answer from the phone")
        data = os.read(self.proc.stdout.fileno(), 65536)
        if not data:
            raise ReaderError("the helper on the phone ended")
        self.buffer += data

    def _line(self, deadline):
        while b"\n" not in self.buffer:
            self._more(deadline)
        line, self.buffer = self.buffer.split(b"\n", 1)
        return line.decode("utf-8", "replace").strip()

    def read(self, what="dump", idle_ms=None):
        """XML of the current screen ("dump") or of the on-screen keyboard's windows ("keys",
        one document per window), once it has been still for idle_ms."""
        return self._ask(f"{what} {int(self.idle_ms if idle_ms is None else idle_ms)} {int(self.idle_timeout_ms)}")

    def tap(self, x, y, hold_ms):
        """Touch the screen for hold_ms."""
        self._ask(f"tap {int(x)} {int(y)} {int(hold_ms)}")

    def _ask(self, request):
        deadline = time.monotonic() + self.read_timeout
        try:
            self.proc.stdin.write(f"{request}\n".encode())
        except OSError as e:
            raise ReaderError(f"the helper on the phone ended ({e})")
        line = self._line(deadline)
        if not line.startswith("OK "):
            raise TryAgain(line)
        size = int(line[3:])
        while len(self.buffer) < size:
            self._more(deadline)
        xml, self.buffer = self.buffer[:size], self.buffer[size:]
        return xml.decode("utf-8", "replace")

    def close(self):
        """Closing its input ends the helper (Android allows only one screen reader at a time)."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
