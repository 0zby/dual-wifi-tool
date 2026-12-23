#!/usr/bin/env python3
"""DualLink for the BE200. Run from a terminal with python3 DualLink.py.
Requires Tk, NetworkManager, iw, iproute2 and sudo. Optional ping for RTT.
The metric-90 IPv4 route takes precedence over the manual metric-100 test.
Only use on your two trusted networks. Stop VPNs first. IPv6 is unchanged.
"""
import fcntl
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess as sp
import sys
import threading
import time
import uuid
from collections import deque
from statistics import median

A, B = "wlp9s0f0", "wlan1"
DEVS = (A, B)
POLICY = Path("/proc/sys/net/ipv4/fib_multipath_hash_policy")
TAG = ["default", "metric", "90", "proto", "242"]


def run(*args, data=None, timeout=10):
    p = sp.run(args, input=data, capture_output=True, text=True, timeout=timeout,
               env=dict(os.environ, LC_ALL="C.UTF-8"))
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip() or args[0] + " failed")
    return p.stdout.rstrip("\n")


def routes():
    return json.loads(run("ip", "-j", "-4", "route", "show", "default"))


def gateways(rows):
    return tuple(next((r["gateway"] for r in rows if r.get("dev") == d
                       and "gateway" in r and "linkdown" not in r.get("flags", [])), None)
                 for d in DEVS)


def hops(gws, weight):
    result = []
    for dev, gw, n in zip(DEVS, gws, (weight, 100-weight)):
        if n:
            result.extend(["nexthop", "via", gw, "dev", dev, "weight", str(n)])
    return result


def privileged():
    """Small line protocol. Only accept a weight, a health check or stop."""
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    made = installed = False
    old = expected = None
    errors = []
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    def reply(msg):
        print(json.dumps(msg), flush=True)

    def cleanup(action):
        try:
            action()
        except Exception as e:
            errors.append(str(e))

    try:
        phy = Path("/sys/class/net") / A / "phy80211"
        if not phy.exists():
            raise RuntimeError("Cannot find the BE200 on " + A)
        if not Path("/sys/class/net", B).exists():
            run("iw", "dev", A, "interface", "add", B, "type", "managed")
            made = True
        if not phy.samefile(Path("/sys/class/net", B, "phy80211")):
            raise RuntimeError("wlan1 belongs to another radio.")
        reply("created" if made else "ready")
        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "stop":
                break
            rows = routes()
            gws = gateways(rows)
            if not all(gws) or gws[0] == gws[1] or (expected and expected != gws):
                raise RuntimeError("A gateway changed or disappeared. Reconnect both networks.")
            top = [r for r in rows if r.get("metric", 0) <= 90]
            if installed:
                if len(top) != 1 or str(top[0].get("protocol")) != "242":
                    raise RuntimeError("The active route changed. Check your network settings.")
            elif top:
                raise RuntimeError("Another default route has metric 90 or lower. Check VPN or Ethernet.")
            if cmd != "check":
                w = int(cmd)
                if not 0 <= w <= 100:
                    raise ValueError("Invalid weight")
                if not installed:
                    expected = gws
                    old = POLICY.read_text().strip()
                    if old != "1":
                        POLICY.write_text("1\n")
                run("ip", "-4", "route", "replace" if installed else "add",
                    *TAG, *hops(gws, w))
                installed = True
            reply("ok")
    except Exception as e:
        errors.append(str(e))
    finally:
        if installed:
            cleanup(lambda: run("ip", "-4", "route", "del", *TAG))
        if old is not None and old != "1":
            def reset():
                if POLICY.read_text().strip() == "1":
                    POLICY.write_text(old + "\n")
            cleanup(reset)
        if made:
            cleanup(lambda: run("iw", "dev", B, "del"))
        reply(" | ".join(errors) or "stopped")


def nm(*args, **kw):
    return run("nmcli", "-t", "-e", "no", *args, **kw)


def active(dev):
    return nm("-g", "GENERAL.CON-UUID", "device", "show", dev).strip().replace("--", "")


def ssid(dev):
    if not Path("/sys/class/net", dev).exists():
        return ""
    out = run("iw", "dev", dev, "link")
    return next((s.split("SSID: ", 1)[1] for s in out.splitlines()
                 if s.lstrip().startswith("SSID: ")), "")


def scan():
    current = [ssid(d) for d in DEVS]
    networks = nm("-f", "SSID", "device", "wifi", "list", "ifname", A,
                  "--rescan", "yes", timeout=25)
    return current, sorted(set(filter(None, networks.splitlines()+current)), key=str.casefold)


class Session:
    def __init__(self):
        self.proc = None
        self.profiles = []
        self.previous = {}

    def ask(self, cmd=None):
        p = self.proc
        if cmd is not None:
            p.stdin.write(str(cmd)+"\n")
            p.stdin.flush()
        line = p.stdout.readline()
        if not line:
            raise RuntimeError("Helper ended. Check sudo in the terminal.")
        msg = json.loads(line)
        if msg not in ("created", "ready", "ok", "stopped"):
            raise RuntimeError(msg)
        return msg

    def start(self, selections, weight):
        for dev, (name, password, mode) in zip(DEVS, selections):
            if mode != "Open" and not password and ssid(dev) != name:
                raise RuntimeError("Enter the Wi-Fi password for " + name)
        self.proc = sp.Popen(["sudo", "--", "/usr/bin/python3", "-I", "-S",
                              str(Path(__file__).resolve()), "--helper"],
                             stdin=sp.PIPE, stdout=sp.PIPE, text=True)
        created = self.ask() == "created"
        for _ in range(40):
            try:
                active(B)
                break
            except RuntimeError:
                time.sleep(.25)
        for dev, (name, password, mode) in zip(DEVS, selections):
            if ssid(dev) == name:
                continue
            original = active(dev)
            uid = str(uuid.uuid4())
            opts = []
            secret = ""
            if mode != "Open":
                if not password:
                    raise RuntimeError("The previous network disconnected. Retry with its password.")
                opts = ["wifi-sec.key-mgmt", "sae" if mode == "WPA3" else "wpa-psk",
                        "wifi-sec.psk-flags", "2"]
                secret = "802-11-wireless-security.psk:" + password + "\n"
            nm("connection", "add", "save", "no", "type", "wifi", "ifname", dev,
               "con-name", "DualLink-"+dev, "connection.uuid", uid, "ssid", name,
               "autoconnect", "no", *opts)
            self.profiles.append(uid)
            if original and not (dev == B and created):
                self.previous[dev] = original
            nm("-w", "35", "connection", "up", "uuid", uid, "ifname", dev,
               "passwd-file", "/dev/stdin", data=secret, timeout=40)
        for _ in range(25):
            if all(gateways(routes())):
                break
            time.sleep(.4)
        self.ask(weight)

    def stop(self):
        errors = []
        p = self.proc
        if p:
            try:
                p.stdin.close()  # EOF triggers the same cleanup as Stop
                remaining = p.stdout.read().splitlines()
                if remaining and json.loads(remaining[-1]) != "stopped":
                    errors.append(json.loads(remaining[-1]))
                if p.wait() and not remaining:
                    errors.append("Check helper output in the terminal.")
            except Exception as e:
                errors.append(str(e))
        for uid in self.profiles:
            try:
                nm("connection", "delete", "uuid", uid)
            except Exception as e:
                errors.append(str(e))
        for dev, uid in self.previous.items():
            try:
                if active(dev) != uid:
                    nm("-w", "20", "connection", "up", "uuid", uid, "ifname", dev, timeout=25)
            except Exception as e:
                errors.append(str(e))
        return " | ".join(errors)


class Tuner:
    """Try a 10-point step, then compare two busy 30-second windows."""
    def __init__(self):
        self.samples = []
        self.base = None
        self.direction = 10

    def sample(self, speed, weight):
        if speed < 10:
            self.samples.clear()
            if self.base:
                old, _ = self.base
                self.base = None
                return old
            return
        self.samples.append(speed)
        if len(self.samples) < 30:
            return
        score = median(self.samples)
        self.samples.clear()
        if self.base:
            old, previous = self.base
            self.base = None
            if score < previous * 1.05:
                self.direction *= -1
                return old
            return
        if not 10 <= weight+self.direction <= 90:
            self.direction *= -1
        self.base = weight, score
        return max(10, min(90, weight+self.direction))


def counters(dev):
    try:
        root = Path("/sys/class/net", dev, "statistics")
        return tuple(int((root / (key+"_bytes")).read_text()) for key in ("rx", "tx"))
    except OSError:
        return None


def latency(dev):
    try:
        s = run("ping", "-4", "-n", "-I", dev, "-c", "1", "-W", "1", "1.1.1.1", timeout=3)
        return s.split("time=")[1].split()[0] + " ms"
    except Exception:
        return "—"


def gui():
    import tkinter as tk
    from tkinter import ttk, messagebox

    # Prevent a second copy from interfering with the active session.
    lock = open(__file__, "rb")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("DualLink is already open.")
    root = tk.Tk()
    root.title("DualLink  •  BE200")
    navy, muted, blue, green = "#142940", "#52657b", "#2164d7", "#00836c"
    paper = "#f2f5fa"
    root.configure(bg=paper)
    root.minsize(720, 590)
    style = ttk.Style()
    style.theme_use("clam")
    style.configure("TButton", padding=8)
    style.configure("Start.TButton", background=blue, foreground="white")
    style.map("Start.TButton", background=[("active", "#194fae"), ("disabled", muted)])
    style.configure("TCheckbutton", background=paper)
    style.configure("TScale", background=paper)

    def row(parent, bg=paper):
        f = tk.Frame(parent, bg=bg)
        f.pack(fill="x", pady=5)
        return f

    def label(parent, text, size=10, color=navy, bold=False, **opts):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=color, anchor="w",
                        font=("Sans", size, "bold" if bold else "normal"), **opts)

    main = tk.Frame(root, bg=paper, padx=20, pady=12)
    main.pack(fill="both", expand=True)
    header = row(main)
    label(header, "DualLink", 21, navy, True).pack(side="left")
    state = label(header, "Ready", 11, muted, True)
    state.pack(side="right", padx=10)
    scan_btn = ttk.Button(header, text="Scan Wi-Fi")
    scan_btn.pack(side="right")
    cards = row(main)
    fields, stats, rtts = [], [], ["—", "—"]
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
        fields.append((name, password, mode))
        stats.append(stat)
    summary = row(main)
    total = label(summary, "0.0 Mbps", 19, navy, True)
    total.pack(side="left")
    peak = label(summary, "Peak  0.0 Mbps", 10, muted)
    peak.pack(side="right")
    graph = tk.Canvas(main, bg="white", height=130, highlightthickness=0)
    graph.pack(fill="both", expand=True)
    label(main, "Download over 60 seconds    •    Dark line shows combined traffic", 9, muted).pack(fill="x")
    controls = row(main)
    ratio = label(controls, "", 11, navy, True)
    ratio.pack(side="left")
    auto = tk.BooleanVar()
    toggle = ttk.Checkbutton(controls, text="Auto-tune during downloads", variable=auto)
    toggle.pack(side="right")
    weight = tk.IntVar(value=50)
    slider = tk.Scale(main, from_=0, to=100, resolution=5, orient="horizontal",
                      variable=weight, showvalue=False, bg=paper, troughcolor="#d6e1f0",
                      highlightthickness=0, bd=0, activebackground=blue)
    slider.pack(fill="x")
    foot = row(main)
    action = ttk.Button(foot, text="Start balancing", style="Start.TButton")
    action.pack(side="right", padx=(10, 0))
    status = label(foot, "Select two networks.", 10, muted, wraplength=470, justify="left")
    status.pack(side="left")
    label(main, "IPv4 flow weights   •   Mobile data may be used   •   Stop restores previous routing",
          9, muted).pack(fill="x")

    events = queue.Queue()
    session = None
    busy = closing = False
    history = deque(maxlen=60)
    previous = [None, None]
    last = time.monotonic()
    highest = ticks = 0
    tuner = Tuner()
    applied = None

    def display(*_):
        w = weight.get()
        ratio.config(text=f"Wi-Fi 1   {w}%      /      Wi-Fi 2   {100-w}%")
    weight.trace_add("write", display)
    display()

    def reset_tuner():
        nonlocal tuner
        tuner = Tuner()
        slider.config(state="disabled" if auto.get() else "normal")
    toggle.config(command=reset_tuner)

    def task(kind, fn):
        nonlocal busy
        busy = True
        action.config(state="disabled")
        scan_btn.config(state="disabled")

        def worker():
            try:
                events.put((kind, fn(), ""))
            except Exception as exc:
                events.put((kind, None, str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def rescan():
        status.config(text="Looking for nearby networks…")
        task("scan", scan)
    scan_btn.config(command=rescan)

    def stop(reason=""):
        state.config(text="Restoring…")
        status.config(text="Removing temporary settings…")
        task("stop", lambda: " | ".join(filter(None, (reason, session.stop()))))

    def click():
        nonlocal session, applied, highest
        if session:
            stop()
            return
        choices = [tuple(x.get() for x in widgets) for widgets in fields]
        if not all(c[0] for c in choices) or choices[0][0] == choices[1][0]:
            status.config(text="Choose two different Wi-Fi networks.")
            return
        for name, pw, mode in fields:
            pw.delete(0, "end")
            for widget in (name, pw, mode):
                widget.config(state="disabled")
        session = Session()
        applied = weight.get()
        highest = 0
        history.clear()
        reset_tuner()
        state.config(text="Connecting…")
        status.config(text="Check the terminal for the sudo prompt.")
        task("start", lambda: session.start(choices, applied))
    action.config(command=click)

    def close(*_):
        nonlocal closing
        closing = True
        if busy:
            status.config(text="Waiting to close. Complete any terminal prompt.")
        elif session:
            stop()
        else:
            root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: events.put(("exit", None, "")))

    def poll():
        nonlocal busy, session, applied
        try:
            kind, result, err = events.get_nowait()
        except queue.Empty:
            root.after(100, poll)
            return
        if kind == "exit":
            root.after(100, poll)
            close()
            return
        if kind == "ping":
            rtts[:] = result or ["—", "—"]
            root.after(100, poll)
            return
        busy = False
        if kind == "stop":
            session = applied = None
            err = err or result
            state.config(text="Check settings" if err else "Stopped")
            action.config(text="Start balancing")
            for name, pw, mode in fields:
                name.config(state="normal")
                pw.config(state="normal")
                mode.config(state="readonly")
            status.config(text="Stopped. Previous routing restored." if not err else "Check terminal or reconnect.")
        elif err and session:
            stop(err)
            root.after(100, poll)
            return
        elif kind == "scan" and not err:
            current, names = result
            for i, (box, _, _) in enumerate(fields):
                box.config(values=names)
                if current[i]:
                    box.set(current[i])
            status.config(text="Choose networks or keep the connected pair.")
            state.config(text="  +  ".join(filter(None, current))[:36] or "Ready")
        elif kind in ("start", "apply"):
            state.config(text="Balancing")
            status.config(text=f"Active IPv4 split  {applied}% / {100-applied}%   •   RTT to 1.1.1.1")
            action.config(text="Stop & restore")
        if err:
            messagebox.showerror("DualLink", err, parent=root)
            status.config(text="Check settings and try again.")
        if closing:
            if session:
                stop()
            else:
                root.destroy()
                return
        if not busy:
            action.config(state="normal")
            scan_btn.config(state="disabled" if session else "normal")
        root.after(100, poll)

    def draw():
        graph.delete("all")
        width, height = graph.winfo_width(), graph.winfo_height()
        cap = max(10, max(s[2] for s in history)*1.1)
        for k in range(1, 4):
            y = height*k/4
            graph.create_line(0, y, width, y, fill="#e6edf6")
        for i, color in enumerate((blue, green, navy)):
            points = [(width-4-(len(history)-1-j)*(width-8)/59,
                       height-5-s[i]*(height-10)/cap) for j, s in enumerate(history)]
            if len(points) >= 2:
                graph.create_line(*points, fill=color, width=2 if i < 2 else 3)

    def tick():
        nonlocal last, highest, ticks, applied
        now = time.monotonic()
        elapsed = max(.01, now-last)
        last = now
        ticks += 1
        speeds = []
        for i, dev in enumerate(DEVS):
            new = counters(dev)
            old = previous[i]
            previous[i] = new
            down, up = ([max(0, a-b)*8e-6/elapsed for a, b in zip(new, old)]
                        if new and old else (0., 0.))
            speeds.append(down)
            stats[i].config(text=(f"↓ {down:.1f}   ↑ {up:.1f} Mbps    {rtts[i]}"
                                  if new else "Interface inactive"))
        speed = sum(speeds)
        history.append((*speeds, speed))
        highest = max(highest, speed)
        total.config(text=f"{speed:.1f} Mbps    /    {speed/8:.2f} MB/s")
        peak.config(text=f"Peak   {highest:.1f} Mbps")
        draw()
        if session and not busy and not closing:
            if ticks % 5 == 0:
                threading.Thread(target=lambda: events.put(("ping", [latency(d) for d in DEVS], "")),
                                 daemon=True).start()
            if auto.get():
                candidate = tuner.sample(speed, applied)
                if candidate is not None:
                    weight.set(candidate)
            if weight.get() != applied:
                applied = weight.get()
                task("apply", lambda: session.ask(applied))
            elif ticks % 5 == 0:
                task("check", lambda: session.ask("check"))
        root.after(1000, tick)

    rescan()
    root.after(100, poll)
    root.after(250, tick)
    root.mainloop()


def main() -> None:
    if sys.argv[1:] == ["--helper"] and os.geteuid() == 0:
        privileged()
    else:
        if os.geteuid() == 0:
            sys.exit("Run python3 DualLink.py as your ordinary desktop user.")
        missing = [x for x in ("nmcli", "iw", "ip", "sudo", "/usr/bin/python3") if not shutil.which(x)]
        if missing:
            sys.exit("Missing commands: " + ", ".join(missing))
        try:
            gui()
        except ModuleNotFoundError as e:
            sys.exit(f"{e}. Install Tk for Python 3 (python3-tk on Debian/Ubuntu).")


if __name__ == "__main__":
    main()
