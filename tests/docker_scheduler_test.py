import importlib.util
import subprocess
import threading
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

SCHEDULER_PATH = Path(__file__).resolve().parents[1] / "docker" / "scheduler.py"
_spec = importlib.util.spec_from_file_location("docker_scheduler", SCHEDULER_PATH)
assert _spec is not None and _spec.loader is not None
scheduler = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scheduler)

BERLIN = ZoneInfo("Europe/Berlin")


def test_parse_sync_time_accepts_hh_mm():
    assert scheduler.parse_sync_time("03:00") == time(3, 0)
    assert scheduler.parse_sync_time(" 23:59 ") == time(23, 59)


@pytest.mark.parametrize("value", ["3", "24:00", "03:60", "aa:bb", "03:00:00", ""])
def test_parse_sync_time_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        scheduler.parse_sync_time(value)


def test_next_run_later_today():
    now = datetime(2026, 12, 8, 1, 0, tzinfo=BERLIN)
    assert scheduler.next_run(now, time(3, 0), BERLIN) == datetime(
        2026, 12, 8, 3, 0, tzinfo=BERLIN
    )


def test_next_run_tomorrow_when_time_has_passed():
    now = datetime(2026, 12, 8, 14, 0, tzinfo=BERLIN)
    assert scheduler.next_run(now, time(3, 0), BERLIN) == datetime(
        2026, 12, 9, 3, 0, tzinfo=BERLIN
    )


def test_next_run_exactly_at_run_time_schedules_next_day():
    now = datetime(2026, 12, 8, 3, 0, tzinfo=BERLIN)
    assert scheduler.next_run(now, time(3, 0), BERLIN) == datetime(
        2026, 12, 9, 3, 0, tzinfo=BERLIN
    )


def test_next_run_accepts_utc_input():
    now = datetime(2026, 12, 8, 1, 30, tzinfo=timezone.utc)  # 02:30 in Berlin
    run = scheduler.next_run(now, time(3, 0), BERLIN)
    assert run.astimezone(timezone.utc) == datetime(
        2026, 12, 8, 2, 0, tzinfo=timezone.utc
    )


def test_next_run_across_spring_forward_keeps_local_time():
    # Clocks jump from 02:00 to 03:00 on 2026-03-29 in Berlin.
    now = datetime(2026, 3, 28, 4, 0, tzinfo=BERLIN)
    run = scheduler.next_run(now, time(3, 0), BERLIN)
    assert run.astimezone(timezone.utc) == datetime(
        2026, 3, 29, 1, 0, tzinfo=timezone.utc
    )
    assert run.timestamp() - now.timestamp() == 22 * 3600


def test_next_run_moves_nonexistent_local_time_forward():
    now = datetime(2026, 3, 28, 12, 0, tzinfo=BERLIN)
    run = scheduler.next_run(now, time(2, 30), BERLIN)
    assert run.astimezone(timezone.utc) == datetime(
        2026, 3, 29, 1, 30, tzinfo=timezone.utc
    )


def test_next_run_across_fall_back_keeps_local_time():
    # Clocks go back from 03:00 to 02:00 on 2026-10-25 in Berlin.
    now = datetime(2026, 10, 24, 4, 0, tzinfo=BERLIN)
    run = scheduler.next_run(now, time(3, 0), BERLIN)
    assert run.astimezone(timezone.utc) == datetime(
        2026, 10, 25, 2, 0, tzinfo=timezone.utc
    )
    assert run.timestamp() - now.timestamp() == 24 * 3600


def test_main_rejects_invalid_configuration(monkeypatch, capsys):
    monkeypatch.setenv("SYNC_TIME", "25:00")
    assert scheduler.main([]) == 2
    assert "invalid configuration" in capsys.readouterr().err


def test_main_rejects_unknown_time_zone(monkeypatch):
    monkeypatch.setenv("SYNC_TIME", "03:00")
    monkeypatch.setenv("TZ", "Not/AZone")
    assert scheduler.main([]) == 2


class FakeProcess:
    def __init__(self, return_code, timeouts_before_exit=0, on_timeout=None):
        self.return_code = return_code
        self.timeouts_left = timeouts_before_exit
        self.on_timeout = on_timeout

    def wait(self, timeout=None):
        if self.timeouts_left:
            self.timeouts_left -= 1
            if self.on_timeout:
                self.on_timeout()
            raise subprocess.TimeoutExpired("kptncook", timeout)
        return self.return_code


def test_run_command_runs_kptncook_with_args(monkeypatch):
    calls = []

    def fake_popen(command):
        calls.append(command)
        return FakeProcess(3)

    monkeypatch.setattr(scheduler.subprocess, "Popen", fake_popen)
    assert scheduler.run_command(["sync"], threading.Event()) == 3
    assert calls == [["kptncook", "sync"]]


def test_run_command_lets_running_command_finish_after_stop(monkeypatch, capsys):
    stop = threading.Event()
    process = FakeProcess(0, timeouts_before_exit=2, on_timeout=stop.set)
    monkeypatch.setattr(scheduler.subprocess, "Popen", lambda command: process)

    assert scheduler.run_command(["sync"], stop) == 0
    output = capsys.readouterr().out
    assert output.count("waiting for the running command to finish") == 1
    assert "finished: exit code 0" in output


def test_main_runs_command_at_scheduled_time_and_stops(monkeypatch):
    monkeypatch.setenv("SYNC_TIME", "03:00")
    monkeypatch.setenv("TZ", "Europe/Berlin")
    monkeypatch.setattr(
        scheduler.signal, "signal", lambda signum, handler: None
    )  # keep pytest's own handlers
    clock = {"now": datetime(2026, 12, 8, 2, 59, 59, tzinfo=BERLIN).timestamp()}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock["now"], tz)

    monkeypatch.setattr(scheduler, "datetime", FakeDatetime)
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])

    original_wait = threading.Event.wait

    def fast_wait(self, timeout=None):
        clock["now"] += timeout or 0
        return original_wait(self, 0)

    monkeypatch.setattr(threading.Event, "wait", fast_wait)

    runs = []

    def fake_run_command(args, stop):
        runs.append((args, clock["now"]))
        stop.set()
        return 0

    monkeypatch.setattr(scheduler, "run_command", fake_run_command)

    assert scheduler.main([]) == 0
    assert runs == [(["sync"], datetime(2026, 12, 8, 3, 0, tzinfo=BERLIN).timestamp())]
