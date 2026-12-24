"""Tk front end for DualLink. Only the main thread touches widgets."""
import fcntl
import queue
import signal
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk

from .network import Session, counters, latency, scan
from .privileged import DEVS
from .tuner import Tuner
from .bandwidth import BandwidthTest


class DualLinkApp:
    """One window and its current balancing session."""

    def __init__(self):
        self.lock = open(__file__, "rb")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise SystemExit("DualLink is already open.") from None

        self.root = tk.Tk()
        self.root.title("DualLink  •  BE200")
        self.root.minsize(720, 590)
        self.events = queue.SimpleQueue()
        self.session: Session | None = None
        self.applied: int | None = None
        self.busy = False
        self.closing = False
        self.history = deque(maxlen=60)
        self.previous = [None, None]
        self.last = time.monotonic()
        self.highest = self.ticks = 0
        self.tuner = Tuner()
        self.configure_style()
        self.build_ui()
        self.bind_events()
        self.bandwidth_test = BandwidthTest()

    def configure_style(self):
        self.colors = ("#2164d7", "#00836c", "#142940")
        blue, _, _ = self.colors
        self.muted = muted = "#52657b"
        self.paper = paper = "#f2f5fa"
        self.root.configure(bg=paper)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", padding=8)
        style.configure("Start.TButton", background=blue, foreground="white")
        style.map("Start.TButton", background=[("active", "#194fae"), ("disabled", muted)])
        style.configure("TCheckbutton", background=paper)
        style.configure("TScale", background=paper)

    def build_ui(self):
        blue, green, navy = self.colors
        paper, muted = self.paper, self.muted

        def row(parent, bg=paper):
            f = tk.Frame(parent, bg=bg)
            f.pack(fill="x", pady=5)
            return f

        def label(parent, text, size=10, color=navy, bold=False, **opts):
            return tk.Label(parent, text=text, bg=parent["bg"], fg=color, anchor="w",
                            font=("Sans", size, "bold" if bold else "normal"), **opts)

        main = tk.Frame(self.root, bg=paper, padx=20, pady=12)
        main.pack(fill="both", expand=True)
        header = row(main)
        label(header, "DualLink", 21, navy, True).pack(side="left")
        self.state = label(header, "Ready", 11, muted, True)
        self.state.pack(side="right", padx=10)
        self.connect_btn = ttk.Button(
            header,
            text="Connect",
            style="Start.TButton"
        )
        self.connect_btn.pack(side="right", padx=5)
        self.scan_btn = ttk.Button(header, text="Scan Wi-Fi")
        self.scan_btn.pack(side="right")
        cards = row(main)
        self.fields, self.stats, self.rtts = [], [], ["—", "—"]
        for i, (dev, color) in enumerate(zip(DEVS, (blue, green))):
            card = tk.Frame(cards, bg="white", padx=12, pady=10)
            card.grid(row=0, column=i, sticky="nsew", padx=(0, 5) if not i else (5, 0))
            cards.columnconfigure(i, weight=1, uniform="cards")
            label(card, f"●  Wi-Fi {i+1}    /    {dev}", 11, color, True).pack(fill="x")
            name = ttk.Combobox(card, width=23)
            name.pack(fill="x", pady=6)
            line = row(card, "white")
            mode = ttk.Combobox(line, values=("WPA2", "WPA3", "Open"), width=7, state="readonly")
            mode.current(0)
            mode.pack(side="left", padx=(0, 6))
            password = ttk.Entry(line, show="•", width=14)
            password.pack(side="left", fill="x", expand=True)
            label(card, "Password above • leave blank if connected", 9, muted).pack(fill="x")
            stat = label(card, "Waiting for traffic", 10, color, True)
            stat.pack(fill="x", pady=(9, 0))
            self.fields.append((name, password, mode))
            self.stats.append(stat)
        summary = row(main)
        self.test_btn = ttk.Button(
            summary,
            text="Test bandwidth"
        )
        self.test_btn.pack(side="right", padx=5)
        self.total = label(summary, "0.0 Mbps", 19, navy, True)
        self.total.pack(side="left")
        self.peak = label(summary, "Peak  0.0 Mbps", 10, muted)
        self.peak.pack(side="right")
        self.graph = tk.Canvas(main, bg="white", height=130, highlightthickness=0)
        self.graph.pack(fill="both", expand=True)
        label(main, "Download over 60 seconds    •    Dark line shows combined traffic", 9, muted).pack(fill="x")
        controls = row(main)
        self.ratio = label(controls, "", 11, navy, True)
        self.ratio.pack(side="left")
        self.auto = tk.BooleanVar()
        self.toggle = ttk.Checkbutton(controls, text="Auto-tune during downloads", variable=self.auto)
        self.toggle.pack(side="right")
        self.weight = tk.IntVar(value=50)
        self.slider = tk.Scale(main, from_=0, to=100, resolution=5, orient="horizontal",
                          variable=self.weight, showvalue=False, bg=paper, troughcolor="#d6e1f0",
                          highlightthickness=0, bd=0, activebackground=blue)
        self.slider.pack(fill="x")
        foot = row(main)
        self.action = ttk.Button(foot, text="Start balancing", style="Start.TButton")
        self.action.pack(side="right", padx=(10, 0))
        self.status = label(foot, "Select two networks.", 10, muted, wraplength=470, justify="left")
        self.status.pack(side="left")
        label(main, "IPv4 flow weights   •   Mobile data may be used   •   Stop restores previous routing",
              9, muted).pack(fill="x")

    def bind_events(self):
        self.weight.trace_add("write", self.display)
        self.display()
        self.toggle.config(command=self.reset_tuner)
        self.scan_btn.config(command=self.rescan)
        self.connect_btn.config(command=self.click)
        self.action.config(
            command=self.toggle_balancing,
            state="disabled"
        )
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.test_btn.config(command=self.toggle_bandwidth_test)

    def display(self, *_):
        w = self.weight.get()
        self.ratio.config(text=f"Wi-Fi 1   {w}%      /      Wi-Fi 2   {100-w}%")

    def reset_tuner(self):
        self.tuner = Tuner()
        self.slider.config(state="disabled" if self.auto.get() else "normal")

    def task(self, kind, fn):
        """Serialise session operations and report their results to poll()."""
        self.busy = True
        self.action.config(state="disabled")
        self.scan_btn.config(state="disabled")
        self.connect_btn.config(state="disabled")

        def worker():
            try:
                result = fn()
            except Exception as exc:
                self.events.put((kind, None, str(exc) or type(exc).__name__))
            else:
                self.events.put((kind, result, ""))

        threading.Thread(target=worker, daemon=True).start()

    def rescan(self):
        self.status.config(text="Looking for nearby networks…")
        self.task("scan", scan)

    def click(self):
        if self.busy or self.closing:
            return
        if self.session is None:
            self.start()
        else:
            self.stop()


    def toggle_bandwidth_test(self):
        test = self.bandwidth_test
        if test.running():
            test.cancel()
        elif test.proc is None and not self.closing:
            try:
                test.start()
            except OSError as exc:
                messagebox.showerror("Bandwidth test", str(exc), parent=self.root)
        self.refresh_test_button()

    def refresh_test_button(self):
        test = self.bandwidth_test
        error = test.finish()
        seconds = test.remaining()
        if self.closing or (test.cancelled and test.running()):
            self.test_btn.config(text="Stopping…", state="disabled")
        elif seconds:
            self.test_btn.config(text=f"Retry in {seconds}s", state="disabled")
        elif test.running():
            self.test_btn.config(text="Cancel test", state="normal")
        else:
            self.test_btn.config(text="Test bandwidth", state="normal")
        if error and not self.closing:
            messagebox.showwarning("Bandwidth test", error, parent=self.root)

    def toggle_balancing(self):
        if self.busy or self.closing or self.session is None:
            return

        session = self.session

        if self.applied is None:
            self.applied = self.weight.get()
            self.reset_tuner()
            self.task("enable", lambda: session.enable_balancing(self.applied))
        else:
            self.task("disable", session.disable_balancing)


    def start(self):
        choices = [tuple(x.get() for x in widgets) for widgets in self.fields]
        if not all(c[0] for c in choices) or choices[0][0] == choices[1][0]:
            self.status.config(text="Choose two different Wi-Fi networks.")
            return
        for name, pw, mode in self.fields:
            pw.delete(0, "end")
            for widget in (name, pw, mode):
                widget.config(state="disabled")
        session = self.session = Session()
        self.applied = None
        self.highest = self.ticks = 0
        self.history.clear()
        self.reset_tuner()
        self.state.config(text="Connecting…")
        self.status.config(text="Waiting for administrator authentication.")
        self.task("start", lambda: session.connect(choices))

    def stop(self, reason=""):
        session = self.session
        if session is None:
            return
        self.state.config(text="Restoring…")
        self.status.config(text="Removing temporary settings…")

        def restore():
            try:
                error = session.stop()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            return " | ".join(filter(None, (reason, error)))

        self.task("stop", restore)

    def close(self):
        self.closing = True
        self.bandwidth_test.cancel()
        if self.busy:
            self.status.config(text="Waiting for authentication to finish.")
        elif self.session is not None:
            self.stop()
        else:
            self.root.destroy()

    def poll(self):
        try:
            kind, result, error = self.events.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll)
            return
        if kind == "exit":
            self.close()
        elif kind == "ping":
            source, values = result
            if source is self.session:
                self.rtts = values
        else:
            self.finish_task(kind, result, error)

        # close() destroys the window only after pending work has finished.
        if not self.closing or self.busy:
            self.root.after(100, self.poll)

    def finish_task(self, kind, result, error):
        self.busy = False
        if kind == "stop":
            self.session = self.applied = None
            self.rtts = ["—", "—"]
            error = error or result
            self.state.config(text="Check settings" if error else "Stopped")
            self.action.config(text="Start balancing")
            self.connect_btn.config(text="Connect")
            for name, pw, mode in self.fields:
                name.config(state="normal")
                pw.config(state="normal")
                mode.config(state="readonly")
            self.status.config(text="Stopped. Previous routing restored.")
        elif error and self.session is not None:
            self.stop(error)
            return
        elif kind == "scan" and not error:
            current, names = result
            for i, (box, _, _) in enumerate(self.fields):
                box.config(values=names)
                if current[i]:
                    box.set(current[i])
            self.status.config(text="Choose networks or keep the connected pair.")
            self.state.config(text="  +  ".join(filter(None, current))[:36] or "Ready")
        elif kind == "start":
            self.state.config(text="Connected")
            self.status.config(text="Both networks connected. Balancing disabled.")
            self.connect_btn.config(text="Disconnect")

        elif kind in ("enable", "apply"):
            self.state.config(text="Balancing")
            self.status.config(
                text=f"Active IPv4 split  {self.applied}% / {100 - self.applied}%"
            )
            self.action.config(text="Stop balancing")

        elif kind == "disable":
            self.applied = None
            self.state.config(text="Connected")
            self.status.config(text="Balancing disabled. Both networks connected.")
            self.action.config(text="Start balancing")

        if error:
            self.status.config(text="Check settings and try again.")
            messagebox.showerror("DualLink", error, parent=self.root)
        if self.closing:
            self.close()
            return
        self.connect_btn.config(state="normal")
        self.action.config(state="normal" if self.session else "disabled")
        self.scan_btn.config(state="disabled" if self.session else "normal")

    def draw(self):
        graph = self.graph
        graph.delete("all")
        width, height = graph.winfo_width(), graph.winfo_height()
        cap = max(10, max(s[2] for s in self.history) * 1.1)
        for k in range(1, 4):
            y = height * k / 4
            graph.create_line(0, y, width, y, fill="#e6edf6")
        for i, color in enumerate(self.colors):
            points = [
                (width - 4 - (len(self.history) - 1 - j) * (width - 8) / 59,
                 height - 5 - sample[i] * (height - 10) / cap)
                for j, sample in enumerate(self.history)
            ]
            if len(points) >= 2:
                graph.create_line(*points, fill=color, width=2 if i < 2 else 3)

    def tick(self):
        now = time.monotonic()
        elapsed = max(.01, now - self.last)
        self.last = now
        self.ticks += 1
        speeds = []
        for i, dev in enumerate(DEVS):
            new = counters(dev)
            old = self.previous[i]
            self.previous[i] = new
            down = up = 0.0
            if new and old:
                down, up = (max(0, a - b) * 8e-6 / elapsed for a, b in zip(new, old))
            speeds.append(down)
            text = f"↓ {down:.1f}   ↑ {up:.1f} Mbps    {self.rtts[i]}" if new else "Interface inactive"
            self.stats[i].config(text=text)
        speed = sum(speeds)
        self.history.append((*speeds, speed))
        self.highest = max(self.highest, speed)
        self.total.config(text=f"{speed:.1f} Mbps    /    {speed/8:.2f} MB/s")
        self.peak.config(text=f"Peak   {self.highest:.1f} Mbps")
        self.draw()
        if not self.busy and not self.closing:
            self.update_balance(speed)
        self.refresh_test_button()
        self.root.after(1000, self.tick)

    def update_balance(self, speed):
        session = self.session
        if session is None or self.applied is None:
            return
        check_due = self.ticks % 5 == 0
        if check_due:
            threading.Thread(target=self.ping, args=(session,), daemon=True).start()
        if self.auto.get():
            candidate = self.tuner.sample(speed, self.applied)
            if candidate is not None:
                self.weight.set(candidate)
        weight = self.weight.get()
        if weight != self.applied:
            self.applied = weight
            self.task("apply", lambda: session.ask(weight))
        elif check_due:
            self.task("check", lambda: session.ask("check"))

    def ping(self, session):
        # Ignore late replies from a previous session in poll().
        values = [latency(dev) for dev in DEVS]
        self.events.put(("ping", (session, values), ""))

    def request_exit(self, *_):
        self.events.put(("exit", None, ""))

    def run(self):
        previous = {}
        try:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, self.request_exit)
            self.rescan()
            self.root.after(100, self.poll)
            self.root.after(250, self.tick)
            self.root.mainloop()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            self.lock.close()


def gui() -> None:
    """Entry point used by app.py."""
    DualLinkApp().run()
