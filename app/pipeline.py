"""Build -> save -> print. One at a time."""

from __future__ import annotations

import logging
import threading
from datetime import datetime

from app import printers
from app.brief import fetch, rank, refine, render
from app.brief.model import Page
from app.settings import Settings
from app.store import Store

log = logging.getLogger(__name__)


class Busy(Exception):
    pass


class BuildError(Exception):
    pass


def seen_rows(page: Page) -> list[dict]:
    """What Trends counts: every story found, marked if it was printed."""
    printed = {i.url for _, story in page.sections() for i in story.items}
    return [{
        "links": (links := [i.url for i in s.items]), "keywords": s.keywords,
        "topics": s.topics, "publishers": s.publishers, "printed": not printed.isdisjoint(links),
    } for s in page.found]


def make_page(settings: Settings, skip_links: set[str]) -> tuple[Page, str]:
    """Fetch, rank and choose. Returns the page and a note for the reader, often empty."""
    items, failed = fetch.fetch_all(settings)
    stories = rank.rank(rank.group([i for i in items if i.url not in skip_links]), settings)
    if not stories:
        raise BuildError("Every feed failed or had nothing new.")
    found, note = stories, ""
    if refine.available(settings):
        try:
            stories = refine.refine(stories, settings)
        except Exception as error:
            log.warning("Claude step failed, using keyword ranking: %s", error)
            note = f"The Claude step failed, so keyword ranking was used ({type(error).__name__})."
    page = rank.choose(stories, failed, settings)
    page.found = found
    if not page.sections():
        raise BuildError("No stories matched. Add topics or allow more off-topic stories.")
    return page, note


class Pipeline:
    def __init__(self, store: Store):
        self.store = store
        self._lock = threading.Lock()
        self.activity = ""          # shown in the UI while something runs
        self.last_error = store.get("last_error", "")

    def _set_error(self, message: str) -> None:
        self.last_error = message
        self.store.put("last_error", message)

    def _claim(self, activity: str) -> None:
        if not self._lock.acquire(blocking=False):
            raise Busy("Something is already running. Try again in a moment.")
        self.activity = activity

    def _release(self) -> None:
        self.activity = ""
        self._lock.release()

    # --- work, called with the lock held ---

    def _build(self) -> str:
        settings = self.store.settings()
        now = datetime.now(settings.zone)
        today = now.date()
        old = self.store.report(today.isoformat())
        try:
            page, note = make_page(
                settings, self.store.used_links(today, settings.no_repeat_days))
            pdf = render.render(page, settings, today)
        except Exception as error:
            log.exception("Build failed")
            self._set_error(f"{now:%b %d, %H:%M}: "
                            + (str(error) if isinstance(error, BuildError)
                               else f"The build failed ({type(error).__name__}). See the log."))
            raise
        stories = [{
            "section": section, "headline": s.headline, "text": s.text, "source": s.source,
            "url": s.lead.url, "topics": s.topics, "links": [i.url for i in s.items],
        } for section, s in page.sections()]
        if old and old["print_job"] and old["print_state"] == "waiting":
            printers.cancel(old["print_job"])
        self.store.save_report(today.isoformat(), now.isoformat(timespec="seconds"),
                               settings.title, stories, page.failed, note, pdf)
        try:
            self.store.save_seen(today.isoformat(), seen_rows(page))
        except Exception:       # charts are not worth losing the brief over
            log.exception("Could not save the counts for Trends")
        self._set_error("")
        log.info("Built the brief for %s with %d stories", today, len(stories))
        return today.isoformat()

    def _print(self, day: str) -> None:
        """Print a saved report. Problems are recorded on the report, not raised."""
        settings, report = self.store.settings(), self.store.report(day)
        if report is None:
            return
        if report["print_job"]:     # a retry must not leave two copies queued
            printers.cancel(report["print_job"])
        name = settings.printer
        if not name:
            self.store.set_print(day, "failed", "No printer is set up yet.")
            return
        job = ""
        try:
            self.store.set_print(day, "printing")
            job = printers.submit(name, self.store.pdf_path(day), f"brief-{day}", settings.paper)
            self.store.set_print(day, "printing", job=job)
            if printers.wait(name, job):
                self.store.set_print(day, "printed", f"Sent to {name}", job)
            else:
                self.store.set_print(day, "waiting",
                                     f"Still queued. {printers.status(name)}", job)
        except Exception as error:
            log.warning("Printing %s failed: %s", day, error)
            message = str(error) if isinstance(error, printers.PrinterError) else "Printing failed."
            self.store.set_print(day, "failed", message, job)

    def refresh_waiting(self) -> None:
        """Notice jobs that went through after we stopped waiting for them."""
        for report in self.store.reports():
            if report["print_state"] != "waiting":
                continue
            name = report["print_job"].rpartition("-")[0]
            try:
                if not printers.is_queued(name, report["print_job"]):
                    self.store.set_print(report["day"], "printed", f"Sent to {name}",
                                         report["print_job"])
            except printers.PrinterError as error:
                log.debug("Could not check %s: %s", report["print_job"], error)

    # --- entry points ---

    def run(self, print_after: bool) -> str:
        """Build now, in this thread. Returns the report's date."""
        self._claim("Building the brief")
        try:
            day = self._build()
            if print_after:
                self.activity = "Printing"
                self._print(day)
            return day
        finally:
            self._release()

    def start_build(self) -> None:
        self._claim("Building the brief")
        self._background(self._build)

    def start_print(self, day: str) -> None:
        self._claim("Printing")
        self._background(lambda: self._print(day))

    def _background(self, work) -> None:
        def target() -> None:
            try:
                work()
            except Exception:
                pass    # already logged and recorded
            finally:
                self._release()
        threading.Thread(target=target, daemon=True).start()
