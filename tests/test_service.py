"""Storage, pipeline, schedule and printing."""

import json
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import printers
from app.pipeline import Busy, Pipeline
from app.scheduler import MAX_ATTEMPTS, Scheduler
from app.store import Store

NY = ZoneInfo("America/New_York")


def save(store, day, headline="Hello", links=("https://a.example/1",)):
    store.save_report(day, f"{day}T05:30:00", "Daily Brief",
                      [{"headline": headline, "links": list(links)}], [], "", b"%PDF")


def test_rolling_window_keeps_a_year(store):
    today = date(2026, 12, 31)
    kept, gone = today - timedelta(days=365), today - timedelta(days=366)
    for day in (today, kept, gone):
        save(store, day.isoformat())
    assert store.delete_expired(today, 365) == 1
    assert [r["day"] for r in store.reports()] == [today.isoformat(), kept.isoformat()]
    assert not store.pdf_path(gone.isoformat()).exists()
    assert store.pdf_path(kept.isoformat()).exists()


def test_search_and_replace(store):
    save(store, "2026-01-01", "Éclair prices rise")
    save(store, "2026-01-02", "Something else")
    assert [r["day"] for r in store.reports("RISE éclair")] == ["2026-01-01"]
    save(store, "2026-01-02", "Rebuilt")
    assert len(store.reports()) == 2 and store.report("2026-01-02")["stories"][0]["headline"] == "Rebuilt"


def test_used_links_window(store):
    save(store, "2026-01-01", links=["old"])
    save(store, "2026-01-05", links=["recent"])
    save(store, "2026-01-10", links=["today"])
    assert store.used_links(date(2026, 1, 10), 7) == {"recent"}


def test_bad_day_cannot_escape_the_folder(store):
    with pytest.raises(ValueError):
        store.pdf_path("../../etc/passwd")


def test_one_bad_saved_setting_does_not_lose_the_rest(store, settings):
    store.put("settings", {**settings.model_dump(), "paper": "Papyrus", "gone": 1, "title": "Mine"})
    loaded = store.settings()
    assert (loaded.title, loaded.paper, len(loaded.feeds)) == ("Mine", "Letter", 3)


# --- schedule ---

class FakePipeline:
    def __init__(self, *errors):
        self.runs, self.errors = [], list(errors)

    def run(self, print_after):
        self.runs.append(print_after)
        if self.errors:
            raise self.errors.pop(0)


def at(day, hour, minute=0, fold=0):
    return datetime(2026, 6, day, hour, minute, fold=fold, tzinfo=NY)


@pytest.fixture
def scheduler(store):
    scheduler = Scheduler(store, FakePipeline())
    scheduler.reset(at(1, 4))
    return scheduler


def test_runs_once_when_due(scheduler):
    scheduler.tick(at(1, 5, 29))
    assert scheduler.pipeline.runs == []
    for minute in (30, 31, 45):
        scheduler.tick(at(1, 5, minute))
    assert scheduler.pipeline.runs == [True]
    scheduler.tick(at(2, 5, 30))
    assert len(scheduler.pipeline.runs) == 2


def test_catches_up_after_sleep_and_survives_restart(scheduler, store):
    scheduler.tick(at(3, 14))
    assert len(scheduler.pipeline.runs) == 1
    again = Scheduler(store, FakePipeline())
    again.tick(at(3, 15))
    assert again.pipeline.runs == []


def test_first_start_after_the_time_waits_for_tomorrow(scheduler):
    scheduler.reset(at(1, 12))
    scheduler.tick(at(1, 12, 1))
    assert scheduler.pipeline.runs == []
    assert scheduler.next_run(at(1, 12, 1)) == at(2, 5, 30)


def test_days_and_switches(scheduler, store, settings):
    store.save_settings(settings.model_copy(update={"schedule_days": [0], "auto_print": False}))
    scheduler.tick(at(2, 9))            # a Tuesday
    assert scheduler.pipeline.runs == []
    scheduler.tick(at(8, 9))            # a Monday
    assert scheduler.pipeline.runs == [False]
    store.save_settings(settings.model_copy(update={"schedule_enabled": False}))
    scheduler.tick(at(9, 9))
    assert len(scheduler.pipeline.runs) == 1 and scheduler.next_run(at(9, 9)) is None


def test_daylight_saving(store, settings):
    store.save_settings(settings.model_copy(update={"schedule_time": "02:30"}))
    scheduler = Scheduler(store, FakePipeline())
    # Spring forward: 02:30 does not exist on March 8, 2026.
    scheduler.reset(datetime(2026, 3, 8, 1, 0, tzinfo=NY))
    scheduler.tick(datetime(2026, 3, 8, 3, 0, tzinfo=NY))
    assert len(scheduler.pipeline.runs) == 1
    # Fall back: 01:30 happens twice on November 1, 2026.
    store.save_settings(settings.model_copy(update={"schedule_time": "01:30"}))
    scheduler.reset(datetime(2026, 11, 1, 0, 30, tzinfo=NY))
    scheduler.tick(datetime(2026, 11, 1, 1, 30, fold=0, tzinfo=NY))
    scheduler.tick(datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=NY))
    assert len(scheduler.pipeline.runs) == 2


def test_failures_retry_then_give_up(scheduler):
    scheduler.pipeline = FakePipeline(*[RuntimeError()] * 20)
    now = at(1, 5, 30)
    for _ in range(24 * 4):
        scheduler.tick(now)
        now += timedelta(minutes=10)
        if now.day != 1:
            break
    assert len(scheduler.pipeline.runs) == MAX_ATTEMPTS
    scheduler.tick(at(2, 5, 30))
    assert len(scheduler.pipeline.runs) == MAX_ATTEMPTS + 1


def test_busy_does_not_use_up_the_day(scheduler):
    scheduler.pipeline = FakePipeline(Busy())
    scheduler.tick(at(1, 5, 30))
    scheduler.tick(at(1, 5, 31))
    assert len(scheduler.pipeline.runs) == 2


# --- pipeline and printing ---

class FakeCups:
    def __init__(self, monkeypatch, queued=False, error=None):
        self.commands, self.queued, self.error, self.jobs = [], queued, error, 0
        monkeypatch.setattr(printers, "run", self)

    def __call__(self, *command, **_):
        self.commands.append(command)
        if self.error and command[0] == "lp":
            raise printers.PrinterError(self.error)
        if command[0] == "lp":
            self.jobs += 1
            return f"request id is Office-{self.jobs} (1 file(s))\n"
        if command[:2] == ("lpstat", "-W"):
            return f"Office-{self.jobs} brief 1024 today\n" if self.queued else ""
        return "printer Office is idle.\n"


@pytest.fixture
def pipeline(store, settings):
    store.save_settings(settings.model_copy(update={"printer": "Office"}))
    return Pipeline(store)


def test_build_and_print(pipeline, store, monkeypatch):
    cups = FakeCups(monkeypatch)
    day = pipeline.run(print_after=True)
    report = store.report(day)
    assert report["print_state"] == "printed"
    assert store.pdf_path(day).read_bytes().startswith(b"%PDF")
    lp = next(c for c in cups.commands if c[0] == "lp")
    assert lp[:3] == ("lp", "-d", "Office") and "media=Letter" in lp
    assert pipeline.run(print_after=False) == day       # today's own links do not block a rebuild
    assert store.report(day)["stories"] == report["stories"]


def test_failed_print_keeps_the_report(pipeline, store, monkeypatch):
    FakeCups(monkeypatch, error="No such printer")
    report = store.report(pipeline.run(print_after=True))
    assert (report["print_state"], report["print_message"]) == ("failed", "No such printer")


def test_offline_printer_then_retry_does_not_duplicate(pipeline, store, monkeypatch):
    cups = FakeCups(monkeypatch, queued=True)
    monkeypatch.setattr(printers.wait, "__defaults__", (0,))
    monkeypatch.setattr(printers.time, "sleep", lambda _: None)
    day = pipeline.run(print_after=True)
    assert store.report(day)["print_state"] == "waiting"
    cups.queued = False
    pipeline.start_print(day)
    deadline = time.monotonic() + 5
    while pipeline.activity and time.monotonic() < deadline:
        time.sleep(0)
    assert ("cancel", "Office-1") in cups.commands
    assert store.report(day)["print_state"] == "printed"


def test_waiting_job_is_noticed_when_it_finishes(pipeline, store, monkeypatch):
    save(store, "2026-01-01")
    store.set_print("2026-01-01", "waiting", "queued", "Office-1")
    FakeCups(monkeypatch)
    pipeline.refresh_waiting()
    assert store.report("2026-01-01")["print_state"] == "printed"


def test_only_one_run_at_a_time(pipeline):
    pipeline._claim("x")
    with pytest.raises(Busy):
        pipeline.run(print_after=False)


@pytest.mark.parametrize("args, uri", [
    (("socket", "192.168.1.5", None, ""), "socket://192.168.1.5:9100"),
    (("ipp", "printer.lan", None, ""), "ipp://printer.lan:631/ipp/print"),
    (("lpd", "10.0.0.2", 1515, "/q1/"), "lpd://10.0.0.2:1515/q1"),
])
def test_printer_addresses(args, uri):
    assert printers.build_uri(*args) == uri


@pytest.mark.parametrize("args", [
    ("file", "x", None, ""), ("ipp", "a b", None, ""), ("ipp", "-oops", None, ""),
    ("ipp", "host/path", None, ""), ("ipp", "u@host", None, ""), ("ipp", "", None, ""),
    ("ipp", "h", 70000, ""), ("ipp", "h", None, "a?b=c"), ("ipp", "h", None, "../x"),
])
def test_bad_printer_addresses(args):
    with pytest.raises(printers.PrinterError):
        printers.build_uri(*args)


@pytest.mark.parametrize("name", ["", "-x", "a b", "a;b", "a/b", "é"])
def test_bad_printer_names(name):
    with pytest.raises(printers.PrinterError):
        printers.register(name, "ipp://h/x", "everywhere")


def test_session_key_is_private_and_stable(tmp_path):
    store = Store(tmp_path)
    assert store.secret() == Store(tmp_path).secret()
    assert (tmp_path / "session.key").stat().st_mode & 0o077 == 0
    assert json.dumps(store.get("missing", None)) == "null"
