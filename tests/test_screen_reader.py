import sys
import unittest
from unittest import mock

from wa_sender import adb as adb_module
from wa_sender.adb import Adb
from wa_sender.screen_reader import ReaderError, ScreenReader

# stands in for `adb shell`: speaks the helper's protocol, then does what the test wants
HELPER = """
import sys
out = sys.stdout.buffer
out.write(b"READY\\n"); out.flush()
for i, line in enumerate(sys.stdin):
    if i == {die_at}: sys.exit(1)
    if i == {err_at}: out.write(b"ERR screen changed\\n"); out.flush(); continue
    xml = ("<hierarchy>\u05e9\u05dc\u05d5\u05dd %d</hierarchy>" % i).encode("utf-8")
    out.write(b"OK %d\\n" % len(xml) + xml); out.flush()
"""


def helper(die_at=-1, err_at=-1):
    return ScreenReader([sys.executable, "-c", HELPER.replace("{die_at}", str(die_at))
                         .replace("{err_at}", str(err_at))])


class ScreenReaderTests(unittest.TestCase):
    def test_reads_repeatedly_and_ends(self):
        r = helper()
        self.assertEqual([r.read(), r.read()], [f"<hierarchy>\u05e9\u05dc\u05d5\u05dd {i}</hierarchy>" for i in (0, 1)])
        r.close()
        self.assertIsNotNone(r.proc.returncode)

    def test_start_failure(self):
        with self.assertRaises(ReaderError):
            ScreenReader([sys.executable, "-c", "print('ERR nope')"])

    def test_screen_changing_during_a_read_is_read_again(self):
        a = Adb("P1")
        with mock.patch.object(a, "run"), \
                mock.patch.object(adb_module, "ScreenReader", lambda cmd: helper(err_at=0)):
            with a.fast_screen_reading():
                self.assertIn(" 1</hierarchy>", a.dump_ui())
                self.assertIsNotNone(a.reader)

    def test_falls_back_to_the_built_in_reader(self):
        a = Adb("P1")
        with mock.patch.object(a, "run", return_value="<?xml built-in"), \
                mock.patch.object(adb_module, "ScreenReader", lambda cmd: helper(die_at=1)):
            with a.fast_screen_reading():
                self.assertIn("<hierarchy>", a.dump_ui())
                self.assertEqual(a.dump_ui(), "<?xml built-in")     # the helper ended
                self.assertIsNone(a.reader)
        with mock.patch.object(a, "run", return_value="<?xml built-in"), \
                mock.patch.object(adb_module, "ScreenReader", side_effect=ReaderError("x")):
            with a.fast_screen_reading():
                self.assertEqual(a.dump_ui(), "<?xml built-in")


if __name__ == "__main__":
    unittest.main()
