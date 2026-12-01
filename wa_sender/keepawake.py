"""Keep the server's phones awake while it runs, and restore their settings after.

While running, for each of the server's phones (config["devices"]):
  - screen timeout set to the maximum (works without charging, e.g. adb over Wi-Fi)
  - "Stay awake while charging" on   (svc power stayon true)
  - every `keep_awake_interval` seconds: if the screen is off and the phone is not
    busy sending, wake it.
Each setting is tried on its own; one being blocked by the phone does not stop the
other. Original values are saved to a file before being changed and only the settings
that were actually changed are restored: on a clean stop, at startup for connected
phones that are no longer server phones, and on a later stop after a crash.
"""

import json
import logging
import os
import re
import threading

from .adb import AdbError, Adb

logger = logging.getLogger("wa_sender.keepawake")

MAX_TIMEOUT_MS = 2147483647

BLOCKED_HINT = (
    "the phone does not allow adb to change this setting (WRITE_SETTINGS). "
    "OnePlus/OPPO/Realme (ColorOS-based): enable Developer options > 'Disable permission "
    "monitoring'; Xiaomi/Redmi/POCO: enable Developer options > 'USB debugging (Security "
    "settings)'; then restart the server. Or by hand: Developer options > 'Stay awake' on "
    "and the longest screen timeout")


def _is_blocked(error):
    return "WRITE_SETTINGS" in str(error) or "SecurityException" in str(error)


class KeepAwake:
    def __init__(self, config, pool, adb_factory=None):
        self.cfg = config
        self.pool = pool
        self.adb_factory = adb_factory or (lambda serial: Adb(serial, config["adb_path"]))
        self.state_file = config["keep_awake_state_file"]
        self.originals = self._load()
        self.applied = set()
        self._stop = threading.Event()
        self._thread = None

    # ---------- saved original settings ----------

    def _load(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
            if data:
                logger.info("found saved original settings for %s (from an earlier run)",
                            ", ".join(data))
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logger.warning("could not read %s: %s", self.state_file, e)
            return {}

    def _save(self):
        folder = os.path.dirname(os.path.abspath(self.state_file))
        os.makedirs(folder, exist_ok=True)
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(self.originals, f, indent=2)

    # ---------- per phone ----------

    def _log(self, serial):
        return logging.LoggerAdapter(logger, {"device": serial})

    def _apply(self, serial, adb):
        log = self._log(serial)
        if serial not in self.originals:
            self.originals[serial] = {
                "screen_off_timeout": adb.shell("settings", "get", "system", "screen_off_timeout").strip(),
                "stay_on_while_plugged_in": adb.shell("settings", "get", "global",
                                                      "stay_on_while_plugged_in").strip(),
                "changed": [],
            }
            self._save()
        orig = self.originals[serial]
        changed = orig.setdefault("changed", [])
        log.info("keeping phone awake (original settings: timeout=%s ms, stay_on=%s)",
                 orig["screen_off_timeout"], orig["stay_on_while_plugged_in"])

        steps = [
            ("screen_off_timeout", "screen timeout -> max",
             ("settings", "put", "system", "screen_off_timeout", str(MAX_TIMEOUT_MS))),
            ("stay_on_while_plugged_in", "stay awake while charging -> on",
             ("svc", "power", "stayon", "true")),
        ]
        ok = []
        for key, label, cmd in steps:
            try:
                adb.shell(*cmd)
                ok.append(label)
                if key not in changed:
                    changed.append(key)
                    self._save()
            except AdbError as e:
                if _is_blocked(e):
                    log.warning("could not set %s: %s", label.split(" ->")[0], BLOCKED_HINT)
                else:
                    log.warning("could not set %s: %s", label.split(" ->")[0], e)
        if ok:
            log.info("applied: %s", "; ".join(ok))
        self.applied.add(serial)            # do not retry every tick; retried on reconnect

    def _restore(self, serial, adb):
        """Put back the settings that were changed. Returns True when done."""
        log = self._log(serial)
        orig = self.originals.get(serial, {})
        changed = orig.get("changed", ["screen_off_timeout", "stay_on_while_plugged_in"])
        done = True
        for key in changed:
            value = orig.get(key)
            try:
                if key == "screen_off_timeout" and value not in (None, "", "null"):
                    adb.shell("settings", "put", "system", "screen_off_timeout", value)
                elif key == "stay_on_while_plugged_in":
                    if value not in (None, "", "null"):
                        adb.shell("settings", "put", "global", "stay_on_while_plugged_in", value)
                    else:
                        adb.shell("svc", "power", "stayon", "false")
            except AdbError as e:
                if _is_blocked(e) and "changed" not in orig:
                    continue                # old state file: it was probably never changed
                log.warning("could not restore %s: %s", key, str(e).splitlines()[0])
                done = False
        if done:
            log.info("restored original settings (%s)",
                     ", ".join(f"{k}={orig.get(k)}" for k in changed) or "nothing was changed")
        return done

    def _restore_all(self, serials):
        for serial in list(self.originals):
            if serial not in serials:
                continue
            try:
                if self._restore(serial, self.adb_factory(serial)):
                    del self.originals[serial]
                    self.applied.discard(serial)
            except AdbError as e:
                self._log(serial).warning("could not restore settings: %s", str(e).splitlines()[0])
        self._save()

    def _is_awake(self, adb):
        try:
            out = adb.run("shell", "dumpsys power | grep mWakefulness=")
        except AdbError:
            return True                        # unknown: do not press anything
        m = re.search(r"mWakefulness=(\w+)", out)
        return m is None or m.group(1) == "Awake"

    # ---------- loop ----------

    def restore_leftovers(self):
        """Restore connected phones that have saved settings but are not server phones."""
        leftovers = [s for s in self.originals if s not in self.cfg["devices"]]
        if not leftovers:
            return
        try:
            connected = set(self.pool.connected())
        except AdbError as e:
            logger.warning("cannot list phones to restore leftover settings: %s", e)
            return
        for serial in leftovers:
            if serial in connected:
                self._log(serial).info("not a server phone: restoring settings changed by an earlier run")
            else:
                self._log(serial).warning("has settings changed by an earlier run but is not "
                                          "connected; will restore when it is")
        self._restore_all(connected & set(leftovers))

    def tick(self):
        try:
            online = set(self.pool.online())
        except AdbError as e:
            logger.warning("keep-awake: cannot list phones: %s", e)
            return
        self.applied &= online                 # re-apply when a phone reconnects
        for serial in sorted(online):
            try:
                adb = self.adb_factory(serial)
                if serial not in self.applied:
                    self._apply(serial, adb)
                if not self.pool.busy(serial) and not self._is_awake(adb):
                    self._log(serial).info("screen is off, waking it")
                    adb.keyevent("KEYCODE_WAKEUP")
            except AdbError as e:
                self._log(serial).warning("keep-awake failed: %s", str(e).splitlines()[0])

    def _run(self):
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.cfg["keep_awake_interval"])

    def start(self):
        self.restore_leftovers()
        logger.info("keep-awake on for %s: checking every %ss",
                    ", ".join(self.cfg["devices"]), self.cfg["keep_awake_interval"])
        self._thread = threading.Thread(target=self._run, name="keep-awake", daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the loop and restore the original settings of every connected phone."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)
        try:
            connected = set(self.pool.connected())
        except AdbError as e:
            logger.warning("keep-awake: cannot list phones to restore settings: %s", e)
            connected = set()
        for serial in self.originals:
            if serial not in connected:
                self._log(serial).warning("not connected; its original settings stay saved in %s "
                                          "and will be restored on a later run", self.state_file)
        self._restore_all(connected)
