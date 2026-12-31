"""The web interface."""

from __future__ import annotations

import hashlib
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import available_timezones

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from app import printers, trends
from app.auth import Auth, same_origin
from app.brief import fetch, refine
from app.pipeline import Busy, Pipeline
from app.scheduler import Scheduler
from app.settings import CHARACTERS, THEMES, Feed, Settings
from app.store import DAY, Store

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
PUBLIC = ("/login", "/healthz", "/static/")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'self'; "
                               "frame-ancestors 'self'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["longdate"] = lambda day: f"{(d := date.fromisoformat(day)):%A, %B} {d.day}, {d.year}"
templates.env.filters["zip"] = zip
# Part of the stylesheet and script addresses, so browsers fetch them again after an update.
templates.env.globals["version"] = hashlib.sha256(b"".join(
    (HERE / "static" / name).read_bytes() for name in ("style.css", "app.js"))).hexdigest()[:12]
templates.env.filters["month"] = lambda day: f"{date.fromisoformat(day):%B %Y}"


class NewPrinter(BaseModel):
    name: str
    protocol: str
    host: str
    port: int | None = None
    queue: str = ""
    driver: str


class Theme(BaseModel):
    theme: str


def error_text(errors: list[dict]) -> str:
    """Pydantic errors as short lines, such as "feeds 3 url: must be ..."."""
    lines = []
    for error in errors[:8]:
        where = " ".join(str(p + 1) if isinstance(p, int) else str(p).replace("_", " ")
                         for p in error["loc"] if p != "body")
        lines.append(f"{where}: {error['msg'].removeprefix('Value error, ')}")
    return "\n".join(lines)


def create_app(store: Store, password: str, run_scheduler: bool = True) -> FastAPI:
    auth = Auth(password, store.secret())
    pipeline = Pipeline(store)
    scheduler = Scheduler(store, pipeline)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.interrupted_prints()
        if run_scheduler:
            scheduler.start()
        yield
        scheduler.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.pipeline, app.state.scheduler = pipeline, scheduler
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if request.method not in ("GET", "HEAD") and not same_origin(request):
            response = JSONResponse({"detail": "Request came from another site."}, 403)
        elif not path.startswith(PUBLIC) and not auth.signed_in(request):
            response = (JSONResponse({"detail": "Please sign in again."}, 401)
                        if path.startswith("/api/") else RedirectResponse("/login", 303))
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        # Static files may be kept, but must be checked for changes before each use.
        response.headers["Cache-Control"] = (
            "no-cache" if path.startswith("/static/") else "no-store")
        return response

    # Added last so it wraps guard(), which reads the session.
    app.add_middleware(SessionMiddleware, secret_key=store.secret(), session_cookie="brief",
                       max_age=60 * 60 * 24 * 90, same_site="strict")

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError):
        return JSONResponse({"detail": error_text(error.errors())}, 422)

    @app.exception_handler(printers.PrinterError)
    async def printer_error(_: Request, error: printers.PrinterError):
        return JSONResponse({"detail": str(error)}, 400)

    @app.exception_handler(Busy)
    async def busy(_: Request, error: Busy):
        return JSONResponse({"detail": str(error)}, 409)

    def page(request: Request, name: str, status: int = 200, **values):
        settings = store.settings()
        return templates.TemplateResponse(
            request, name, {"settings": settings, "theme": settings.theme, "themes": THEMES,
                            "page": name.removesuffix(".html"), **values}, status_code=status)

    def existing(day: str) -> dict:
        report = store.report(day) if DAY.fullmatch(day) else None
        if report is None:
            raise HTTPException(404, "There is no report for that day.")
        return report

    # --- pages ---

    @app.get("/healthz")
    def health():
        store.get("schedule")
        return {"ok": True}

    @app.get("/login")
    def login_page(request: Request):
        if auth.signed_in(request):
            return RedirectResponse("/", 303)
        return page(request, "login.html", error="")

    @app.post("/login")
    def login(request: Request, password: Annotated[str, Form()] = ""):
        if auth.blocked():
            return page(request, "login.html", 429,
                        error="Too many wrong passwords. Wait five minutes and try again.")
        if not auth.check(password):
            return page(request, "login.html", 401, error="That password is not right.")
        request.session["auth"] = auth.token
        return RedirectResponse("/", 303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", 303)

    def show(request: Request, report: dict | None, is_today: bool):
        return page(request, "today.html", report=report, is_today=is_today,
                    today=datetime.now(store.settings().zone).date().isoformat(),
                    next_run=scheduler.next_run(), last_error=pipeline.last_error,
                    activity=pipeline.activity)

    @app.get("/")
    def today_page(request: Request):
        today = datetime.now(store.settings().zone).date().isoformat()
        return show(request, store.report(today), True)

    @app.get("/reports/{day}")
    def report_page(request: Request, day: str):
        return show(request, existing(day), False)

    @app.get("/reports/{day}/pdf")
    def report_pdf(day: str, download: bool = False):
        existing(day)
        path = store.pdf_path(day)
        if not path.exists():
            raise HTTPException(404, "The PDF file is missing.")
        return FileResponse(path, media_type="application/pdf", filename=f"brief-{day}.pdf",
                            content_disposition_type="attachment" if download else "inline")

    @app.get("/archive")
    def archive_page(request: Request, q: str = ""):
        q = q.strip()[:100]
        return page(request, "archive.html", reports=store.reports(q), q=q)

    @app.get("/trends")
    def trends_page(request: Request, period: str = "", day: str = "", scope: str = ""):
        settings = store.settings()
        return page(request, "trends.html", periods=trends.PERIODS, trends=trends.build(
            store, settings, datetime.now(settings.zone).date(), period, day, scope))

    @app.get("/settings")
    def settings_page(request: Request):
        return page(request, "settings.html", zones=sorted(available_timezones()),
                    characters=CHARACTERS,
                    printers=store.printers(), has_key=bool(os.environ.get("ANTHROPIC_API_KEY")),
                    llm_on=refine.available(store.settings()))

    @app.get("/printers")
    def printers_page(request: Request):
        problem, choices, rows = "", [], store.printers()
        try:
            if not printers.available():
                raise printers.PrinterError("Printing tools are not installed here. "
                                            "They are included in the Docker image.")
            choices = printers.drivers()
        except printers.PrinterError as error:
            problem = str(error)
        labels = dict(choices)
        for row in rows:
            row["driver_label"] = labels.get(row["driver"], row["driver"])
            try:
                row["status"] = printers.status(row["name"]) if not problem else ""
            except printers.PrinterError as error:
                row["status"] = str(error)
        return page(request, "printers.html", printers=rows, drivers=choices, problem=problem)

    # --- actions ---

    @app.get("/api/status")
    def status():
        today = datetime.now(store.settings().zone).date().isoformat()
        report = store.report(today)
        return {"activity": pipeline.activity, "error": pipeline.last_error,
                "built": report["created_at"] if report else None}

    @app.post("/api/build", status_code=202)
    def build():
        pipeline.start_build()
        return {"ok": True}

    @app.post("/api/reports/{day}/print", status_code=202)
    def print_report(day: str):
        existing(day)
        pipeline.start_print(day)
        return {"ok": True}

    @app.put("/api/settings")
    def save_settings(new: Settings):
        old = store.settings()
        if new.printer and new.printer not in {p["name"] for p in store.printers()}:
            raise HTTPException(400, "That printer no longer exists.")
        store.save_settings(new)
        timing = ("schedule_enabled", "schedule_time", "schedule_days", "timezone")
        if any(getattr(old, k) != getattr(new, k) for k in timing):
            scheduler.reset()
        return {"ok": True}

    @app.put("/api/theme")
    def save_theme(choice: Theme):
        if choice.theme not in THEMES:
            raise HTTPException(400, "Unknown theme.")
        store.save_settings(store.settings().model_copy(update={"theme": choice.theme}))
        return {"ok": True}

    @app.post("/api/test-feed")
    def test_feed(feed: Feed):
        try:
            items = fetch.fetch_feed(feed, store.settings())
        except Exception as error:
            raise HTTPException(400, f"{feed.name}: {error}") from None
        return {"count": len(items), "sample": items[0].title}

    @app.post("/api/printers")
    def add_printer(new: NewPrinter):
        name = new.name.strip()
        if new.driver not in dict(printers.drivers()):
            raise printers.PrinterError("Choose a driver from the list.")
        uri = printers.build_uri(new.protocol, new.host, new.port, new.queue)
        printers.register(name, uri, new.driver)
        store.save_printer(name, uri, new.driver)
        settings = store.settings()
        if not settings.printer:
            store.save_settings(settings.model_copy(update={"printer": name}))
        return {"ok": True}

    def known_printer(name: str) -> str:
        if name not in {p["name"] for p in store.printers()}:
            raise HTTPException(404, "That printer no longer exists.")
        return name

    @app.post("/api/printers/{name}/default")
    def default_printer(name: str):
        store.save_settings(
            store.settings().model_copy(update={"printer": known_printer(name)}))
        return {"ok": True}

    @app.post("/api/printers/{name}/test")
    def test_page(name: str):
        from weasyprint import HTML

        settings = store.settings()
        target = store.root / "test-page.pdf"
        HTML(string=templates.get_template("test_page.html").render(
            name=known_printer(name), settings=settings,
            now=datetime.now(settings.zone))).write_pdf(target)
        job = printers.submit(name, target, "test-page", settings.paper)
        if printers.wait(name, job, seconds=25):
            return {"message": f"Test page sent to {name}."}
        return {"message": f"The test page is still queued. {printers.status(name)}"}

    @app.delete("/api/printers/{name}")
    def delete_printer(name: str):
        known_printer(name)
        try:
            printers.remove(name)
        except printers.PrinterError as error:
            log.warning("Removing %s from CUPS: %s", name, error)
        store.delete_printer(name)
        settings = store.settings()
        if settings.printer == name:
            store.save_settings(settings.model_copy(update={"printer": ""}))
        return {"ok": True}

    return app
