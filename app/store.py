"""SQLite storage for settings, printers and reports. PDFs are files beside it."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.settings import Settings

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS printers (
    name TEXT PRIMARY KEY, uri TEXT NOT NULL, driver TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    day TEXT PRIMARY KEY,           -- YYYY-MM-DD
    created_at TEXT NOT NULL,
    title TEXT NOT NULL,
    stories TEXT NOT NULL,          -- JSON list, in page order
    failed TEXT NOT NULL,           -- JSON list of feed names
    note TEXT NOT NULL DEFAULT '',
    print_state TEXT NOT NULL DEFAULT 'none',   -- none, printing, printed, waiting, failed
    print_message TEXT NOT NULL DEFAULT '',
    print_job TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS seen (   -- one row per story in a day's feeds, for Trends
    day TEXT NOT NULL,
    links TEXT NOT NULL,            -- this and the next three are JSON lists
    keywords TEXT NOT NULL,
    topics TEXT NOT NULL,
    publishers TEXT NOT NULL,
    is_new INTEGER NOT NULL,        -- 0: already counted on an earlier day
    printed INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS seen_day ON seen (day);
"""

LONGEST_AGE_DAYS = 60       # the oldest item any feed may supply; see Settings

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.reports_dir = root / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.root / "brief.db", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:        # commit, or roll back on an exception
                yield db
        finally:
            db.close()

    # --- small values ---

    def get(self, key: str, default: Any = None) -> Any:
        with self._db() as db:
            row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value: Any) -> None:
        with self._db() as db:
            db.execute("INSERT INTO kv VALUES (?, ?) ON CONFLICT (key) DO UPDATE "
                       "SET value = excluded.value", (key, json.dumps(value)))

    def secret(self) -> str:
        """Signs login cookies. Created once, kept out of the environment and repo."""
        path = self.root / "session.key"
        if not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(secrets.token_hex(32))
        return path.read_text()

    # --- settings ---

    def settings(self) -> Settings:
        saved = self.get("settings")
        if saved is None:
            return Settings()
        try:
            return Settings.model_validate(saved)
        except ValidationError as error:
            # An upgrade removed or tightened a field: keep every part that still works.
            log.warning("Some saved settings are no longer valid: %s", error)
            good: dict[str, Any] = {}
            for key, value in saved.items():
                try:
                    Settings.model_validate({key: value})
                    good[key] = value
                except ValidationError:
                    log.warning("Using the default for %r", key)
            return Settings.model_validate(good)

    def save_settings(self, settings: Settings) -> None:
        self.put("settings", settings.model_dump())

    # --- printers ---

    def printers(self) -> list[dict[str, str]]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM printers ORDER BY name")]

    def save_printer(self, name: str, uri: str, driver: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO printers VALUES (?, ?, ?)", (name, uri, driver))

    def delete_printer(self, name: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM printers WHERE name = ?", (name,))

    # --- reports ---

    def pdf_path(self, day: str) -> Path:
        if not DAY.fullmatch(day):
            raise ValueError("bad date")
        return self.reports_dir / f"{day}.pdf"

    def save_report(self, day: str, created_at: str, title: str, stories: list[dict],
                    failed: list[str], note: str, pdf: bytes) -> None:
        """Save the report for `day`, replacing any earlier one."""
        path = self.pdf_path(day)
        partial = path.with_suffix(".tmp")
        partial.write_bytes(pdf)
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO reports (day, created_at, title, stories, failed, note) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (day, created_at, title, json.dumps(stories, ensure_ascii=False),
                 json.dumps(failed, ensure_ascii=False), note))
            partial.replace(path)

    @staticmethod
    def _report(row: sqlite3.Row) -> dict:
        report = dict(row)
        report["stories"] = json.loads(report["stories"])
        report["failed"] = json.loads(report["failed"])
        return report

    def report(self, day: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM reports WHERE day = ?", (day,)).fetchone()
        return self._report(row) if row else None

    def reports(self, search: str = "") -> list[dict]:
        """Newest first. A search matches headlines, any case."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM reports ORDER BY day DESC").fetchall()
        reports = [self._report(r) for r in rows]
        words = search.casefold().split()
        if words:
            for report in reports:
                report["matches"] = [
                    s for s in report["stories"]
                    if all(w in s["headline"].casefold() for w in words)]
            reports = [r for r in reports if r["matches"]]
        return reports

    def set_print(self, day: str, state: str, message: str = "", job: str = "") -> None:
        with self._db() as db:
            db.execute("UPDATE reports SET print_state = ?, print_message = ?, print_job = ? "
                       "WHERE day = ?", (state, message, job, day))

    def interrupted_prints(self) -> None:
        """At startup: nothing can still be printing."""
        with self._db() as db:
            db.execute("UPDATE reports SET print_state = 'failed', print_message = "
                       "'The service restarted while printing. Check the printer before retrying.'"
                       " WHERE print_state IN ('printing', 'waiting')")

    def used_links(self, today: date, days: int) -> set[str]:
        """Links in the last `days` days of reports, not counting today's."""
        with self._db() as db:
            rows = db.execute("SELECT stories FROM reports WHERE day >= ? AND day < ?",
                              ((today - timedelta(days=days)).isoformat(), today.isoformat()))
            return {link for r in rows for s in json.loads(r["stories"]) for link in s["links"]}

    def delete_expired(self, today: date, keep_days: int) -> int:
        """Rolling window: remove reports more than `keep_days` days old."""
        cutoff = (today - timedelta(days=keep_days)).isoformat()
        with self._db() as db:
            days = [r["day"] for r in db.execute("SELECT day FROM reports WHERE day < ?", (cutoff,))]
            for day in days:
                self.pdf_path(day).unlink(missing_ok=True)
            db.execute("DELETE FROM reports WHERE day < ?", (cutoff,))
            db.execute("DELETE FROM seen WHERE day < ?", (cutoff,))
        return len(days)

    # --- counts for Trends ---

    def save_seen(self, day: str, rows: list[dict]) -> None:
        """Save the stories in a day's feeds, replacing any earlier build of that day.

        A story often stays in a feed for days, so it is new only on the first of them.
        """
        since = (date.fromisoformat(day) - timedelta(days=LONGEST_AGE_DAYS + 1)).isoformat()
        with self._db() as db:
            earlier = {link for r in db.execute(
                "SELECT links FROM seen WHERE day >= ? AND day < ?", (since, day))
                for link in json.loads(r["links"])}
            db.execute("DELETE FROM seen WHERE day = ?", (day,))
            db.executemany(
                "INSERT INTO seen VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(day, *(json.dumps(row[k], ensure_ascii=False)
                         for k in ("links", "keywords", "topics", "publishers")),
                  earlier.isdisjoint(row["links"]), row["printed"]) for row in rows])

    def seen(self, start: date, end: date) -> list[dict]:
        """Stories from `start` to `end`, both included."""
        with self._db() as db:
            rows = db.execute(
                "SELECT day, keywords, topics, publishers, is_new, printed FROM seen "
                "WHERE day BETWEEN ? AND ?", (start.isoformat(), end.isoformat())).fetchall()
        return [dict(r) | {k: json.loads(r[k]) for k in ("keywords", "topics", "publishers")}
                for r in rows]

    def seen_days(self) -> list[str]:
        """Days with counts, newest first."""
        with self._db() as db:
            return [r["day"] for r in db.execute("SELECT DISTINCT day FROM seen ORDER BY day DESC")]
