"""Desktop window: pick the phone(s), start/stop the server, watch the live log."""

import copy
import json
import os
import queue
import threading
import webbrowser

import tkinter as tk
from tkinter import messagebox, ttk

from . import logs
from .adb import Adb, AdbError, list_devices
from .server import ApiServer

STATE_FILE = os.path.join("logs", "gui.json")
MAX_LOG_LINES = 5000


def _load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except OSError:
        pass


def _scan(adb_path):
    """[(serial, model, state)] for every phone adb sees."""
    result = []
    for serial, state in list_devices(adb_path):
        model = ""
        if state == "device":
            try:
                model = Adb(serial, adb_path, timeout=10).shell("getprop", "ro.product.model").strip()
            except AdbError:
                pass
        result.append((serial, model, state))
    return result


class App:
    def __init__(self, root, config):
        self.root = root
        self.base_cfg = config
        self.server = None
        self.busy = False
        self.state = _load_state()
        self.events = queue.Queue()          # results from worker threads -> UI thread
        self.log_seen = 0
        self.closed = False

        root.title("WA Sender")
        root.geometry("900x620")
        root.minsize(640, 420)

        frame = ttk.Frame(root, padding=10)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Phones connected via adb — select the one(s) the server should use:"
                  ).pack(anchor="w")
        self.tree = ttk.Treeview(frame, columns=("serial", "model", "state"), show="headings",
                                 height=5, selectmode="extended")
        for col, title, width in (("serial", "Serial", 260), ("model", "Model", 260),
                                  ("state", "State", 120)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="x", pady=(4, 6))

        row = ttk.Frame(frame)
        row.pack(fill="x")
        self.refresh_btn = ttk.Button(row, text="Refresh", command=self.refresh)
        self.refresh_btn.pack(side="left")
        ttk.Label(row, text="   Port:").pack(side="left")
        self.port_var = tk.StringVar(value=str(self.state.get("port", config["port"])))
        self.port_entry = ttk.Entry(row, textvariable=self.port_var, width=7)
        self.port_entry.pack(side="left")
        self.start_btn = ttk.Button(row, text="Start server", command=self.toggle)
        self.start_btn.pack(side="left", padx=(12, 0))
        self.open_btn = ttk.Button(row, text="Open log in browser", command=self.open_logs,
                                   state="disabled")
        self.open_btn.pack(side="left", padx=(6, 0))

        self.gboard_var = tk.BooleanVar(value=self.state.get("gboard", config["text_input"] == "gboard"))
        self.gboard_check = ttk.Checkbutton(
            frame, variable=self.gboard_var,
            text="Type by tapping the phone's Gboard keyboard, emoji too (slower)")
        self.gboard_check.pack(anchor="w", pady=(6, 0))

        self.status_var = tk.StringVar(value="Stopped")
        ttk.Label(frame, textvariable=self.status_var, font=("TkDefaultFont", 12, "bold")
                  ).pack(anchor="w", pady=(8, 4))

        log_frame = ttk.Frame(frame)
        log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(log_frame, wrap="none", state="disabled", height=20,
                           font=("Menlo", 11) if root.tk.call("tk", "windowingsystem") == "aqua"
                           else ("Courier", 10))
        yscroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        xscroll = ttk.Scrollbar(log_frame, orient="horizontal", command=self.log.xview)
        self.log.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        yscroll.pack(side="right", fill="y")
        xscroll.pack(side="bottom", fill="x")
        self.log.pack(side="left", fill="both", expand=True)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.refresh()
        self.poll()

    # ---------- background work ----------

    def _work(self, label, fn, done):
        """Run fn() in a thread; call done(result, error) on the UI thread."""
        def run():
            try:
                self.events.put((done, fn(), None))
            except Exception as e:           # reported in the window
                self.events.put((done, None, e))
        self.status_var.set(label)
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        while True:
            try:
                done, result, error = self.events.get_nowait()
            except queue.Empty:
                break
            done(result, error)
            if self.closed:
                return                       # window destroyed: stop polling
        if logs.buffer is not None:
            self.log_seen, lines = logs.buffer.since(self.log_seen)
            if lines:
                self._append_log(lines)
        self.root.after(200, self.poll)

    def _append_log(self, lines):
        at_bottom = self.log.yview()[1] > 0.999
        self.log.configure(state="normal")
        self.log.insert("end", "\n".join(lines) + "\n")
        extra = int(self.log.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if extra > 0:
            self.log.delete("1.0", f"{extra + 1}.0")
        self.log.configure(state="disabled")
        if at_bottom:
            self.log.see("end")

    # ---------- actions ----------

    def refresh(self):
        self.refresh_btn.configure(state="disabled")
        self._work("Looking for phones…", lambda: _scan(self.base_cfg["adb_path"]), self._refreshed)

    def _refreshed(self, devices, error):
        self.refresh_btn.configure(state="normal")
        if error:
            self.status_var.set(f"adb error: {error}")
            return
        keep = set(self.tree.selection()) or set(self.state.get("devices", []))
        self.tree.delete(*self.tree.get_children())
        usable = []
        for serial, model, state in devices:
            self.tree.insert("", "end", iid=serial, values=(serial, model, state))
            if state == "device":
                usable.append(serial)
        select = [s for s in usable if s in keep] or (usable[:1] if len(usable) == 1 else [])
        if select:
            self.tree.selection_set(select)
        if self.server:
            self.status_var.set(self._running_text())
        elif not devices:
            self.status_var.set("No phone found — connect one (USB debugging on) and press Refresh")
        else:
            self.status_var.set("Stopped — select phone(s) and press Start server")

    def toggle(self):
        if self.busy:
            return
        if self.server:
            self.stop()
        else:
            self.start()

    def start(self):
        selected = [s for s in self.tree.selection()
                    if self.tree.set(s, "state") == "device"]
        if not selected:
            messagebox.showwarning("WA Sender", "Select at least one connected phone "
                                   "(state 'device') first.")
            return
        try:
            port = int(self.port_var.get())
        except ValueError:
            messagebox.showwarning("WA Sender", "Port must be a number.")
            return
        cfg = copy.deepcopy(self.base_cfg)
        cfg["devices"] = selected
        cfg["port"] = port
        gboard = bool(self.gboard_var.get())
        if gboard:
            cfg["text_input"] = "gboard"
        elif cfg["text_input"] == "gboard":
            cfg["text_input"] = "auto"
        try:
            server = ApiServer(cfg)
        except OSError as e:
            messagebox.showerror("WA Sender", f"Cannot listen on port {port}: {e}\n\n"
                                 "Is the server already running (in a terminal)?")
            return
        server.start()
        self.server = server
        self.state.update(devices=selected, port=port, gboard=gboard)
        _save_state(self.state)
        self.start_btn.configure(text="Stop server")
        self.open_btn.configure(state="normal")
        self.port_entry.configure(state="disabled")
        self.gboard_check.configure(state="disabled")
        self.status_var.set(self._running_text())

    def _running_text(self):
        return f"Running on {self.server.url} — phone(s): {', '.join(self.server.config['devices'])}"

    def stop(self, then=None):
        server = self.server
        self.busy = True
        self.start_btn.configure(state="disabled")

        def done(_, error):
            self.server = None
            self.busy = False
            self.start_btn.configure(text="Start server", state="normal")
            self.open_btn.configure(state="disabled")
            self.port_entry.configure(state="normal")
            self.gboard_check.configure(state="normal")
            self.status_var.set(f"Stopped{' (error: %s)' % error if error else ''}")
            if then:
                then()
        self._work("Stopping (restoring phone settings)…", server.stop, done)

    def open_logs(self):
        if self.server:
            webbrowser.open(self.server.url + "/logs?lines=2000")

    def on_close(self):
        if self.busy:
            return
        if self.server:
            self.stop(then=self._destroy)
        else:
            self._destroy()

    def _destroy(self):
        self.closed = True
        self.root.destroy()


def run_gui(config):
    logs.setup_logging(config)
    root = tk.Tk()
    App(root, config)
    root.mainloop()
