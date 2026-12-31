"""Lay a Page out as a one-page PDF."""

from __future__ import annotations

import base64
import logging
import re
from datetime import date
from pathlib import Path

import segno
from jinja2 import Environment, FileSystemLoader

from app.brief.model import Page
from app.settings import Settings

log = logging.getLogger(__name__)
TEMPLATE = "daily_brief.html.j2"
CHARACTERS = Path(__file__).parents[1] / "static" / "characters"


def trim(text: str, limit: int) -> str:
    """Cut to about `limit` words, at a sentence end when one is close."""
    words = text.split()
    if len(words) <= limit * 1.25:
        return text
    kept = " ".join(words[:limit])
    ends = [m.end() for m in re.finditer(r"[.!?][\"”’]?(?=\s|$)", kept)]
    if ends and len(kept[: ends[-1]].split()) >= limit * 0.6:
        return kept[: ends[-1]]
    return kept.rstrip(",;:—-. ") + "…"


def qr(url: str) -> str:
    return segno.make(url, error="m", micro=False).svg_data_uri(border=2, omitsize=True)


def character(settings: Settings) -> str:
    """The drawing for the header as a data address, or nothing when it is off."""
    if not settings.character_enabled:
        return ""
    drawing = (CHARACTERS / f"{settings.character}.svg").read_bytes()
    return "data:image/svg+xml;base64," + base64.b64encode(drawing).decode()


ENV = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True)
ENV.filters.update(trim=trim, qr=qr)


def render(page: Page, settings: Settings, today: date) -> bytes:
    """Return the PDF, dropping the lowest-ranked brief until it fits one page.

    `page` is left holding exactly the stories that were printed.
    """
    from weasyprint import HTML     # needs system libraries, so only load it here

    template = ENV.get_template(TEMPLATE)
    while True:
        markup = template.render(
            page=page, title=settings.title, paper=settings.paper, today=today,
            top_words=settings.top_words, brief_words=settings.brief_words,
            long_words=settings.long_read_words, character=character(settings),
        )
        document = HTML(string=markup).render()
        if len(document.pages) == 1:
            return document.write_pdf()
        if page.briefs:
            dropped = page.briefs.pop()
        elif len(page.top) > 1:
            dropped = page.top.pop()
        else:
            log.warning("Still over one page with one story left; keeping page 1 only.")
            return document.copy(document.pages[:1]).write_pdf()
        log.info("Over one page; dropped: %s", dropped.headline)
