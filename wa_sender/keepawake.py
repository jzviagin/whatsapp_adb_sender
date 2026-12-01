"""Keep connected phones awake while the server runs, and restore their settings after.

While running, for every connected phone:
  - "Stay awake while charging" on   (svc power stayon true)
  - screen timeout set to the maximum (works without charging, e.g. adb over Wi-Fi)
  - every `keep_awake_interval` seconds: if the screen is off and the phone is not
    busy sending, wake it.
The original settings are saved to a file before being changed, so they are restored
on a clean stop, and also on the next clean stop after a crash.
"""

import json
import logging
import os
import re
import threading

from .adb import Adb, AdbError

logger = logging.getLogger("wa_sender.keepawake")

MAX_TIMEOUT_MS = 2147483647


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
            }
            self._save()
        log.info("keeping phone awake (original settings saved: %s)", self.originals[serial])
        adb.shell("settings", "put", "system", "screen_off_timeout", str(MAX_TIMEOUT_MS))
        adb.shell("svc", "power", "stayon", "true")
        self.applied.add(serial)

    def _restore(self, serial, adb):
        log = self._log(serial)
        orig = self.originals.get(serial, {})
        if orig.get("screen_off_timeout") not in (None, "", "null"):
            adb.shell("settings", "put", "system", "screen_off_timeout", orig["screen_off_timeout"])
        if orig.get("stay_on_while_plugged_in") not in (None, "", "null"):
            adb.shell("settings", "put", "global", "stay_on_while_plugged_in",
                      orig["stay_on_while_plugged_in"])
        else:
            adb.shell("svc", "power", "stayon", "false")
        log.info("restored original settings: %s", orig)

    def _is_awake(self, adb):
        try:
            out = adb.run("shell", "dumpsys power | grep mWakefulness=")
        except AdbError:
            return True                        # unknown: do not press anything
        m = re.search(r"mWakefulness=(\w+)", out)
        return m is None or m.group(1) == "Awake"

    # ---------- loop ----------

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
                self._log(serial).warning("keep-awake failed: %s", e)

    def _run(self):
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.cfg["keep_awake_interval"])

    def start(self):
        logger.info("keep-awake on: checking phones every %ss", self.cfg["keep_awake_interval"])
        self._thread = threading.Thread(target=self._run, name="keep-awake", daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the loop and restore the original settings of all reachable phones."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)
        try:
            online = set(self.pool.online())
        except AdbError as e:
            logger.warning("keep-awake: cannot list phones to restore settings: %s", e)
            online = set()
        for serial in list(self.originals):
            if serial not in online:
                self._log(serial).warning("not connected; its original settings stay saved in %s "
                                          "and will be restored on a later stop", self.state_file)
                continue
            try:
                self._restore(serial, self.adb_factory(serial))
                del self.originals[serial]
            except AdbError as e:
                self._log(serial).warning("could not restore settings: %s", e)
        self._save()
