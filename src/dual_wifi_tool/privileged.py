import signal
import os
import sys
import json
from pathlib import Path
import subprocess as sp


A, B = "wlp9s0f0", "wlan1"
DEVS = (A, B)
POLICY = Path("/proc/sys/net/ipv4/fib_multipath_hash_policy")
TAG = ["default", "metric", "90", "proto", "242"]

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


    def disable():
        nonlocal installed, old, expected
        try:
            if installed:
                run("ip", "-4", "route", "del", *TAG)
                installed = False
        finally:
            if old is not None and old != "1" and POLICY.read_text().strip() == "1":
                POLICY.write_text(old + "\n")
            old = expected = None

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

            if cmd == "disable":
                disable()
                reply("ok")
                continue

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
        cleanup(disable)
        if made:
            cleanup(lambda: run("iw", "dev", B, "del"))
        reply(" | ".join(errors) or "stopped")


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


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("This helper requires root privileges.")
    privileged()
