import json
import time
from pathlib import Path
import subprocess as sp
import uuid

from .privileged import run, DEVS, A, B, gateways, routes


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
        self.balancing_enabled = False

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
        self.connect(selections)
        self.enable_balancing(weight)

    def connect(self, selections):
        for dev, (name, password, mode) in zip(DEVS, selections):
            if mode != "Open" and not password and ssid(dev) != name:
                raise RuntimeError("Enter the Wi-Fi password for " + name)
        self.proc = sp.Popen(
            [
                "pkexec", "--disable-internal-agent", "/usr/bin/python3", "-I", "-S",
                str(Path(__file__).resolve().with_name("privileged.py"))
            ],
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
        else:
            raise RuntimeError("Timed out waiting for both IPv4 gateways.")


    def enable_balancing(self, weight=50):
        return self.set_weight(weight)


    def set_weight(self, weight):
        if type(weight) is not int or not 0 <= weight <= 100:
            raise ValueError("Weight must be an integer from 0 to 100.")
        return self.ask(weight)


    def disable_balancing(self):
        return self.ask("disable")


    def disconnect(self):
        return self.stop()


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
