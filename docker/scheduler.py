"""Run a kptncook command once a day inside a long-running container.

The container stays up (so `docker compose up -d`, e.g. from a Portainer
GitOps redeploy, does not start a sync) and runs `kptncook <args>` every day
at SYNC_TIME in the time zone given by TZ.

Environment:
    SYNC_TIME  local time of day as HH:MM (default 03:00)
    TZ         IANA time zone name, e.g. Europe/Berlin (default UTC)

Arguments are passed to kptncook; without arguments it runs `kptncook sync`.
The container does not sync on start. On SIGTERM/SIGINT the scheduler exits;
a sync that is already running is allowed to finish first.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime
from datetime import timezone
from zoneinfo import ZoneInfo

DEFAULT_SYNC_TIME = "03:00"
DEFAULT_COMMAND = ["sync"]
MAX_SLEEP_SECONDS = 300.0


def parse_sync_time(value: str) -> dtime:
    try:
        hours_text, minutes_text = value.strip().split(":")
        hours, minutes = int(hours_text), int(minutes_text)
    except ValueError:
        raise ValueError(f"SYNC_TIME must be HH:MM, got {value!r}") from None
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"SYNC_TIME must be HH:MM, got {value!r}")
    return dtime(hours, minutes)


def _local_run_time(day: date, at: dtime, tz: ZoneInfo) -> datetime:
    """Return the run time on `day`; a time skipped by a DST change moves forward."""
    candidate = datetime.combine(day, at, tzinfo=tz)
    # A nonexistent local time does not survive the round trip through UTC.
    round_trip = candidate.astimezone(timezone.utc).astimezone(tz)
    if round_trip.replace(tzinfo=None) != candidate.replace(tzinfo=None):
        return round_trip
    return candidate


def next_run(now: datetime, at: dtime, tz: ZoneInfo) -> datetime:
    """Return the first run time strictly after `now` (an aware datetime)."""
    local_now = now.astimezone(tz)
    day = local_now.date()
    while True:
        candidate = _local_run_time(day, at, tz)
        if candidate.timestamp() > local_now.timestamp():
            return candidate
        day += timedelta(days=1)


def log(message: str) -> None:
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    print(f"[scheduler {stamp}] {message}", flush=True)


def run_command(args: list[str], stop: threading.Event) -> int:
    log(f"starting: kptncook {' '.join(args)}")
    process = subprocess.Popen(["kptncook", *args])
    announced = False
    while True:
        try:
            return_code = process.wait(timeout=1.0)
            break
        except subprocess.TimeoutExpired:
            if stop.is_set() and not announced:
                log("stop requested, waiting for the running command to finish")
                announced = True
    log(f"finished: exit code {return_code}")
    return return_code


def main(argv: list[str]) -> int:
    args = argv or DEFAULT_COMMAND
    try:
        at = parse_sync_time(os.environ.get("SYNC_TIME", DEFAULT_SYNC_TIME))
        tz = ZoneInfo(os.environ.get("TZ") or "UTC")
    except Exception as exc:  # invalid configuration: fail loudly, do not loop
        print(f"scheduler: invalid configuration: {exc}", file=sys.stderr)
        return 2

    stop = threading.Event()

    def request_stop(signum: int, _frame: object) -> None:
        log(f"received signal {signum}")
        stop.set()

    # As PID 1 in a container, default signal actions are ignored: handle them.
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    log(f"daily run of 'kptncook {' '.join(args)}' at {at:%H:%M} {tz.key}")
    while not stop.is_set():
        target = next_run(datetime.now(timezone.utc), at, tz)
        log(f"next run: {target:%Y-%m-%d %H:%M %Z}")
        # Sleep in short steps so clock changes or host suspend cannot push
        # the run far past its time.
        while not stop.is_set():
            remaining = target.timestamp() - time.time()
            if remaining <= 0:
                break
            stop.wait(min(remaining, MAX_SLEEP_SECONDS))
        if stop.is_set():
            break
        run_command(args, stop)
    log("exiting")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
