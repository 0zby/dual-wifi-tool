"""A cancellable IPv4 test. Cooldowns are local to this app session."""
import math
import subprocess as sp
import time
from email.utils import parsedate_to_datetime
from tempfile import TemporaryFile

PARALLEL_CONNECTIONS = 8
BYTES_PER_CONNECTION = 25_000_000
TEST_COOLDOWN = 60
RATE_LIMIT_COOLDOWN = 300


def retry_seconds(value):
    """Retry-After can be a delay in seconds or an absolute HTTP date."""
    try:
        if value.isascii() and value.isdigit():
            return int(value)
        return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return RATE_LIMIT_COOLDOWN


class BandwidthTest:
    def __init__(self):
        self.proc = None
        self._report = None
        self._until = 0.0
        self.cancelled = False

    def remaining(self):
        return max(0, math.ceil(self._until - time.monotonic()))

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.proc is not None or self.remaining():
            return
        self.cancelled = False
        url = (f"https://speed.cloudflare.com/__down?bytes={BYTES_PER_CONNECTION}"
               f"&id=[1-{PARALLEL_CONNECTIONS}]")
        # Record one small report per request. No download data goes to disk.
        self._report = TemporaryFile()
        try:
            self.proc = sp.Popen([
                "curl", "-q", "-4", "--silent", "--fail", "--http1.1",
                "--parallel", "--parallel-immediate",
                "--parallel-max", str(PARALLEL_CONNECTIONS),
                "--max-time", "60", "--output", "/dev/null",
                "--write-out", "%{http_code}|%{size_download}|%{exitcode}|%header{retry-after}\\n",
                url,
            ], stdout=self._report)
        except OSError:
            self._report.close()
            self._report = None
            raise

    def cancel(self):
        if self.running():
            self.cancelled = True
            self.proc.terminate()

    def finish(self):
        """Collect completed transfers once. Return a message only on failure."""
        if self.proc is None or self.running():
            return None
        code = self.proc.returncode
        self.proc = None
        self._until = time.monotonic() + TEST_COOLDOWN
        with self._report as report:
            report.seek(0)
            lines = report.read().decode(errors="replace").splitlines()
        self._report = None
        delays = []
        failures = []
        for line in lines:
            parts = line.split("|", 3)
            if len(parts) != 4:
                failures.append("Incomplete curl response")
                continue
            status, size, error, retry = parts
            if status == "429":
                delays.append(retry_seconds(retry.strip()))
            elif status not in ("200", "000"):
                failures.append(f"HTTP {status}")
            elif error != "0":
                failures.append(f"curl error {error}")
            elif status != "200" or size != str(BYTES_PER_CONNECTION):
                failures.append("Incomplete download")
        if delays:
            self._until = time.monotonic() + max(TEST_COOLDOWN, max(delays))
            return "Cloudflare rate limit (HTTP 429). Wait for the countdown before testing again."
        if self.cancelled:
            return None
        if failures:
            return f"Bandwidth test incomplete ({failures[0]})."
        if code or len(lines) != PARALLEL_CONNECTIONS:
            return f"Bandwidth test incomplete. Received {len(lines)} reports (curl exit {code})."
        return None
