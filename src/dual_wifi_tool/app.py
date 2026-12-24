#!/usr/bin/env python3
"""DualLink for the BE200. Run from a terminal with python3 DualLink.py.
Requires Tk, NetworkManager, iw, iproute2 and sudo. Optional ping for RTT.
The metric-90 IPv4 route takes precedence over the manual metric-100 test.
Only use on your two trusted networks. Stop VPNs first. IPv6 is unchanged.
"""
import os
import shutil
import sys

from .privileged import privileged
from .gui import gui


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
