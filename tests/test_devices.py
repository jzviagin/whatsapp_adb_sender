import unittest
from unittest import mock

from wa_sender import server
from wa_sender.config import load_config
from wa_sender.server import DevicePool, DeviceSelectionError, resolve_devices
from wa_sender.whatsapp import SendError


def connected(*serials, extra=()):
    return mock.patch.object(server, "list_devices",
                             return_value=[(s, "device") for s in serials] + list(extra))


class ResolveDevicesTests(unittest.TestCase):
    def cfg(self, devices=()):
        c = load_config()
        c["devices"] = list(devices)
        return c

    def test_single_phone_is_chosen(self):
        cfg = self.cfg()
        with connected("A", extra=[("B", "unauthorized")]):
            self.assertEqual(resolve_devices(cfg), ["A"])
        self.assertEqual(cfg["devices"], ["A"])

    def test_several_phones_need_a_choice(self):
        with connected("A", "B"), self.assertRaises(DeviceSelectionError) as ctx:
            resolve_devices(self.cfg())
        self.assertIn("A, B", str(ctx.exception))

    def test_no_phone(self):
        with connected(), self.assertRaises(DeviceSelectionError):
            resolve_devices(self.cfg())

    def test_explicit_choice_kept_even_if_not_connected_yet(self):
        with connected("A", "B"):
            self.assertEqual(resolve_devices(self.cfg(["B", "C"])), ["B", "C"])


class PoolTests(unittest.TestCase):
    def pool(self, devices):
        cfg = load_config()
        cfg["devices"] = devices
        cfg["device_wait_seconds"] = 0
        return DevicePool(cfg)

    def test_default_uses_only_server_phones(self):
        pool = self.pool(["B"])
        with connected("A", "B"):
            self.assertEqual(pool.online(), ["B"])           # keep-awake list
            serial, lock = pool.acquire()
        lock.release()
        self.assertEqual(serial, "B")

    def test_api_can_override_with_any_connected_phone(self):
        pool = self.pool(["B"])
        with connected("A", "B"):
            serial, lock = pool.acquire("A")
        lock.release()
        self.assertEqual(serial, "A")

    def test_override_with_unknown_phone(self):
        with connected("A"), self.assertRaises(SendError) as ctx:
            self.pool(["A"]).acquire("Z")
        self.assertEqual(ctx.exception.http_status, 503)

    def test_server_phone_disconnected(self):
        with connected("A"), self.assertRaises(SendError) as ctx:
            self.pool(["B"]).acquire()
        self.assertIn("B", ctx.exception.detail)

    def test_busy(self):
        pool = self.pool(["A"])
        with connected("A"):
            _, lock = pool.acquire()
            with self.assertRaises(SendError) as ctx:
                pool.acquire()
        lock.release()
        self.assertIn("busy", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main()
