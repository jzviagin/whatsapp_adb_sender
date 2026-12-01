import json
import os
import tempfile
import unittest

from wa_sender.adb import AdbError
from wa_sender.config import load_config
from wa_sender.keepawake import MAX_TIMEOUT_MS, KeepAwake


class FakePhone:
    def __init__(self, timeout="30000", stay_on="0", awake=True, block_system=False):
        self.settings = {"system/screen_off_timeout": timeout, "global/stay_on_while_plugged_in": stay_on}
        self.awake = awake
        self.keys = []
        self.block_system = block_system    # like MIUI without "USB debugging (Security settings)"
        self.puts = 0

    def shell(self, *args):
        if args[:2] == ("settings", "get"):
            return self.settings.get(f"{args[2]}/{args[3]}", "null") + "\n"
        if args[:2] == ("settings", "put"):
            self.puts += 1
            if self.block_system and args[2] == "system":
                raise AdbError("adb failed (255): ...: Exception occurred while executing 'put': | "
                               "java.lang.SecurityException: com.android.shell was not granted "
                               "this permission: android.permission.WRITE_SETTINGS.")
            self.settings[f"{args[2]}/{args[3]}"] = args[4]
        if args[:3] == ("svc", "power", "stayon"):
            self.settings["global/stay_on_while_plugged_in"] = "7" if args[3] == "true" else "0"
        return ""

    def run(self, *args):
        return f"  mWakefulness={'Awake' if self.awake else 'Asleep'}\n"

    def keyevent(self, *keys):
        self.keys.extend(keys)
        self.awake = True


class FakePool:
    def __init__(self, serials, others=()):
        self.serials = list(serials)       # server phones that are connected
        self.others = list(others)         # other connected phones
        self.busy_serials = set()

    def online(self):
        return list(self.serials)

    def connected(self):
        return self.serials + self.others

    def busy(self, serial):
        return serial in self.busy_serials


class KeepAwakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = load_config()
        self.cfg["keep_awake_state_file"] = os.path.join(self.tmp.name, "state.json")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, phones, pool):
        self.cfg["devices"] = list(pool.serials)
        return KeepAwake(self.cfg, pool, adb_factory=lambda s: phones[s])

    def saved(self):
        with open(self.cfg["keep_awake_state_file"]) as f:
            return json.load(f)

    def test_blocked_timeout_still_sets_stay_on_and_does_not_retry(self):
        phone = FakePhone(block_system=True)
        pool = FakePool(["A"])
        ka = self.make({"A": phone}, pool)
        with self.assertLogs("wa_sender.keepawake", "WARNING") as logs:
            ka.tick()
        self.assertIn("USB debugging (Security settings)", "\n".join(logs.output))
        self.assertEqual(phone.settings["system/screen_off_timeout"], "30000")
        self.assertEqual(phone.settings["global/stay_on_while_plugged_in"], "7")
        puts = phone.puts
        ka.tick()
        ka.tick()
        self.assertEqual(phone.puts, puts)          # not retried every 30 s
        ka.stop()                                   # restores only what was changed
        self.assertEqual(phone.settings["global/stay_on_while_plugged_in"], "0")
        self.assertEqual(self.saved(), {})

    def test_leftover_non_server_phone_restored_at_start(self):
        old_phone, server_phone = FakePhone(), FakePhone()
        pool = FakePool(["OLD"])
        self.make({"OLD": old_phone}, pool).tick()     # earlier run used OLD, then crashed
        self.assertEqual(old_phone.settings["system/screen_off_timeout"], str(MAX_TIMEOUT_MS))
        pool2 = FakePool(["NEW"], others=["OLD"])       # now the server runs with NEW only
        ka = self.make({"OLD": old_phone, "NEW": server_phone}, pool2)
        ka.restore_leftovers()
        self.assertEqual(old_phone.settings["system/screen_off_timeout"], "30000")
        self.assertNotIn("OLD", self.saved())
        ka.tick()
        self.assertEqual(old_phone.settings["global/stay_on_while_plugged_in"], "0")  # left alone
        self.assertEqual(server_phone.settings["system/screen_off_timeout"], str(MAX_TIMEOUT_MS))

    def test_other_connected_phones_are_never_touched(self):
        other = FakePhone(awake=False)
        pool = FakePool(["A"], others=["B"])
        ka = self.make({"A": FakePhone(), "B": other}, pool)
        ka.tick()
        ka.stop()
        self.assertEqual(other.puts, 0)
        self.assertEqual(other.keys, [])

    def test_apply_and_restore(self):
        phone = FakePhone()
        pool = FakePool(["A"])
        ka = self.make({"A": phone}, pool)
        ka.tick()
        self.assertEqual(phone.settings["system/screen_off_timeout"], str(MAX_TIMEOUT_MS))
        self.assertEqual(phone.settings["global/stay_on_while_plugged_in"], "7")
        with open(self.cfg["keep_awake_state_file"]) as f:
            self.assertEqual(json.load(f)["A"]["screen_off_timeout"], "30000")
        ka.stop()
        self.assertEqual(phone.settings["system/screen_off_timeout"], "30000")
        self.assertEqual(phone.settings["global/stay_on_while_plugged_in"], "0")
        with open(self.cfg["keep_awake_state_file"]) as f:
            self.assertEqual(json.load(f), {})

    def test_wakes_sleeping_phone_but_not_while_busy(self):
        phone = FakePhone(awake=False)
        pool = FakePool(["A"])
        ka = self.make({"A": phone}, pool)
        pool.busy_serials.add("A")
        ka.tick()
        self.assertEqual(phone.keys, [])
        pool.busy_serials.clear()
        ka.tick()
        self.assertEqual(phone.keys, ["KEYCODE_WAKEUP"])
        ka.tick()                           # already awake: nothing pressed
        self.assertEqual(phone.keys, ["KEYCODE_WAKEUP"])

    def test_originals_survive_a_crash(self):
        phone = FakePhone(timeout="60000")
        pool = FakePool(["A"])
        self.make({"A": phone}, pool).tick()       # first run "crashes" without stop()
        ka2 = self.make({"A": phone}, pool)        # next run sees modified settings ...
        ka2.tick()
        ka2.stop()                                  # ... but restores the real originals
        self.assertEqual(phone.settings["system/screen_off_timeout"], "60000")

    def test_disconnected_phone_keeps_saved_state(self):
        phone = FakePhone()
        pool = FakePool(["A"])
        ka = self.make({"A": phone}, pool)
        ka.tick()
        pool.serials = []
        ka.stop()
        with open(self.cfg["keep_awake_state_file"]) as f:
            self.assertIn("A", json.load(f))

    def test_new_phone_is_picked_up(self):
        a, b = FakePhone(), FakePhone()
        pool = FakePool(["A"])
        ka = self.make({"A": a, "B": b}, pool)
        ka.tick()
        pool.serials = ["A", "B"]
        ka.cfg["devices"] = ["A", "B"]
        ka.tick()
        self.assertEqual(b.settings["system/screen_off_timeout"], str(MAX_TIMEOUT_MS))


if __name__ == "__main__":
    unittest.main()
