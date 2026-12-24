import subprocess as sp
import time


class BandwidthTest:
    def __init__(self):
        self.proc = None
        self.started = None

    def start(self):
        self.proc = sp.Popen(
            [
                "curl",
                "-4",
                "--silent",
                "--fail",
                "--parallel",
                "--parallel-immediate",
                "--parallel-max", "16",
                "--http1.1",
                "--max-time", "60",
                "--output", "/dev/null",
                "--write-out", "%{size_download}\\n",
                "https://speed.cloudflare.com/__down?bytes=20000000&id=[1-16]"
            ],
            stdout=sp.PIPE,
            text=True
        )
        self.started = time.monotonic()

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def cancel(self):
        if self.running():
            self.proc.terminate()
