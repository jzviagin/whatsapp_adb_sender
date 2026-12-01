"""Command line: serve | send | devices | dump."""

import argparse
import json
import logging
import sys

from .adb import Adb, list_devices
from .config import load_config
from .server import DevicePool, handle_send, serve
from .ui import Screen


class _DeviceDefault(logging.Filter):
    def filter(self, record):
        if not hasattr(record, "device"):
            record.device = "-"
        return True


def setup_logging(cfg):
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s [%(device)s] %(message)s", "%H:%M:%S")
    handlers = [logging.StreamHandler(sys.stderr)]
    if cfg.get("log_file"):
        handlers.append(logging.FileHandler(cfg["log_file"], encoding="utf-8"))
    root = logging.getLogger("wa_sender")
    root.setLevel(getattr(logging, str(cfg.get("log_level", "INFO")).upper(), logging.INFO))
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(_DeviceDefault())
        root.addHandler(h)


def main(argv=None):
    p = argparse.ArgumentParser(prog="wa_sender", description="Send WhatsApp messages from an Android phone via adb")
    p.add_argument("--config", help="JSON config file (overrides defaults)")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="debug logging: every screen read, pause and adb command")
    p.add_argument("--log-file", help="also write the log to this file")
    p.add_argument("--debug-dir", help="on failure, save the screen layout and a screenshot here")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the HTTP API")
    s.add_argument("--host")
    s.add_argument("--port", type=int)

    s = sub.add_parser("send", help="send one message now (no server)")
    s.add_argument("number")
    s.add_argument("message")
    s.add_argument("--skip-days", type=int, default=0, help="skip_if_contacted_within_days")
    s.add_argument("--device", help="adb serial")

    sub.add_parser("devices", help="list connected phones")

    s = sub.add_parser("dump", help="save the elements on the phone's screen (to update selectors)")
    s.add_argument("--device", help="adb serial")
    s.add_argument("--out", default="screen_dump.xml")

    args = p.parse_args(argv)
    cfg = load_config(args.config)
    if args.verbose:
        cfg["log_level"] = "DEBUG"
    if args.log_file:
        cfg["log_file"] = args.log_file
    if args.debug_dir:
        cfg["debug_dir"] = args.debug_dir
    setup_logging(cfg)

    if args.cmd == "serve":
        if args.host:
            cfg["host"] = args.host
        if args.port:
            cfg["port"] = args.port
        serve(cfg)
    elif args.cmd == "send":
        body = {"number": args.number, "message": args.message,
                "skip_if_contacted_within_days": args.skip_days, "device": args.device}
        code, result = handle_send(cfg, DevicePool(cfg), body)
        print(json.dumps({"http_status": code, **result}, ensure_ascii=False, indent=2))
        return 0 if code == 200 else 1
    elif args.cmd == "devices":
        for serial, state in list_devices(cfg["adb_path"]):
            print(f"{serial}\t{state}")
    elif args.cmd == "dump":
        xml = Adb(args.device, cfg["adb_path"]).dump_ui()
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(xml)
        for n in Screen(xml, cfg["package"]).nodes:
            if n.rid or n.text or n.desc:
                print(f"id={n.rid!r} text={n.text!r} desc={n.desc!r} bounds={n.bounds}")
        print(f"\nsaved to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
