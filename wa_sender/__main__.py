"""Command line: serve | send | devices | dump."""

import argparse
import json
import sys

from .adb import Adb, list_devices
from .config import load_config
from .logs import setup_logging
from .server import DevicePool, DeviceSelectionError, handle_send, resolve_devices, serve
from .ui import Screen


def main(argv=None):
    p = argparse.ArgumentParser(prog="wa_sender", description="Send WhatsApp messages from an Android phone via adb")
    p.add_argument("--config", help="JSON config file (overrides defaults)")
    p.add_argument("-q", "--quiet", action="store_true",
                   help="console shows steps only (the log file and GET /logs still get everything)")
    p.add_argument("--log-file", help="log file (default logs/wa_sender.log, rotated)")
    p.add_argument("--debug-dir", help="on failure, save the screen layout and a screenshot here")
    p.add_argument("--adb", dest="adb_path", help="path to the adb executable (default: adb on PATH)")
    p.add_argument("--gboard", action="store_true",
                   help="type by tapping the phone's Gboard keyboard, emoji too (slower)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the HTTP API")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--device", action="append", dest="devices", metavar="SERIAL",
                   help="phone this server uses and keeps awake (repeat for several); "
                        "default: the only connected phone")
    s.add_argument("--cors-origin", action="append", dest="cors_origins", metavar="ORIGIN",
                   help="browser origin allowed to call the API, e.g. http://localhost:3000 "
                        "or safari-web-extension://<id> (repeatable)")

    s = sub.add_parser("send", help="send one message now (no server)")
    s.add_argument("number")
    s.add_argument("message")
    s.add_argument("--skip-days", type=int, default=0, help="skip_if_contacted_within_days")
    s.add_argument("--device", help="adb serial")

    sub.add_parser("devices", help="list connected phones")

    sub.add_parser("gui", help="open a window to pick the phone(s) and start/stop the server")

    s = sub.add_parser("dump", help="save the elements on the phone's screen (to update selectors)")
    s.add_argument("--device", help="adb serial")
    s.add_argument("--out", default="screen_dump.xml")

    args = p.parse_args(argv)
    cfg = load_config(args.config)
    if args.quiet:
        cfg["console_level"] = "INFO"
    if args.log_file:
        cfg["log_file"] = args.log_file
    if args.debug_dir:
        cfg["debug_dir"] = args.debug_dir
    if args.adb_path:
        cfg["adb_path"] = args.adb_path
    if args.gboard:
        cfg["text_input"] = "gboard"
    setup_logging(cfg)

    if args.cmd == "gui":
        try:
            from .gui import run_gui
        except ImportError as e:
            print(f"error: the window needs tkinter ({e}). On macOS with Homebrew Python: "
                  "brew install python-tk", file=sys.stderr)
            return 2
        run_gui(cfg)
    elif args.cmd == "serve":
        if args.host:
            cfg["host"] = args.host
        if args.port:
            cfg["port"] = args.port
        if args.devices:
            cfg["devices"] = args.devices
        if args.cors_origins:
            cfg["cors_origins"] = args.cors_origins
        try:
            resolve_devices(cfg)
        except DeviceSelectionError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        serve(cfg)
    elif args.cmd == "send":
        if not args.device:
            try:
                resolve_devices(cfg)
            except DeviceSelectionError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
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
