"""Runs the daily build.

A thread compares the wall clock with the schedule every few seconds. That is
simpler than computing the next run and it handles sleep, restarts and daylight
saving changes for free: once today's time has passed and today's build has not
been done, it is due.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta

from app.pipeline import Busy, Pipeline
from app.settings import Settings
from app.store import Store

log = logging.getLogger(__name__)

POLL_SECONDS = 15
MAX_ATTEMPTS = 5
RETRY_AFTER = timedelta(minutes=10)


def passed(settings: Settings, now: datetime) -> bool:
    return now.time() >= time.fromisoformat(settings.schedule_time)


class Scheduler:
    def __init__(self, store: Store, pipeline: Pipeline):
        self.store, self.pipeline = store, pipeline
        self._stop = threading.Event()
        self._cleaned = ""
        self._retry_at: datetime | None = None
        if store.get("schedule") is None:       # first ever start: no surprise printout
            self.reset()

    def reset(self, now: datetime | None = None) -> None:
        """Call when the schedule changes. Waits for the next time it comes round."""
        settings = self.store.settings()
        now = now or datetime.now(settings.zone)
        self._retry_at = None
        done = now.date().isoformat() if passed(settings, now) else ""
        self.store.put("schedule", {"done": done, "day": "", "attempts": 0})

    def due(self, settings: Settings, now: datetime) -> bool:
        return (settings.schedule_enabled
                and now.weekday() in settings.schedule_days
                and passed(settings, now)
                and self.store.get("schedule")["done"] != now.date().isoformat()
                and (self._retry_at is None or now >= self._retry_at))

    def tick(self, now: datetime | None = None) -> None:
        settings = self.store.settings()
        now = now or datetime.now(settings.zone)
        today = now.date().isoformat()
        if self._cleaned != today:
            removed = self.store.delete_expired(now.date(), settings.retention_days)
            if removed:
                log.info("Removed %d expired reports", removed)
            self._cleaned = today
        if not self.due(settings, now):
            return

        state = self.store.get("schedule")
        attempts = state["attempts"] + 1 if state["day"] == today else 1
        # Recorded before the work starts, so a crash cannot cause endless reprints.
        self.store.put("schedule", {"done": today, "day": today, "attempts": attempts})
        try:
            self.pipeline.run(print_after=settings.auto_print)
            self._retry_at = None
        except Busy:
            self.store.put("schedule", {"done": "", "day": today, "attempts": attempts - 1})
        except Exception:
            if attempts < MAX_ATTEMPTS:
                log.warning("Scheduled build failed (attempt %d); trying again later", attempts)
                self._retry_at = now + RETRY_AFTER
                self.store.put("schedule", {"done": "", "day": today, "attempts": attempts})
            else:
                log.error("Scheduled build failed %d times; giving up until tomorrow", attempts)
                self._retry_at = None

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="scheduler").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
                self.pipeline.refresh_waiting()
            except Exception:
                log.exception("Scheduler error")
            self._stop.wait(POLL_SECONDS)

    def next_run(self, now: datetime | None = None) -> datetime | None:
        """For display only."""
        settings = self.store.settings()
        if not settings.schedule_enabled or not settings.schedule_days:
            return None
        now = now or datetime.now(settings.zone)
        at = time.fromisoformat(settings.schedule_time)
        done = self.store.get("schedule")["done"]
        for ahead in range(9):
            day = now.date() + timedelta(days=ahead)
            if day.weekday() in settings.schedule_days and day.isoformat() != done:
                return datetime.combine(day, at, settings.zone)
        return None
