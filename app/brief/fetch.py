"""Download feeds and turn their entries into Items."""

from __future__ import annotations

import calendar
import html
import logging
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser

from app.brief.model import Item
from app.settings import Feed, Settings, is_web_url

log = logging.getLogger(__name__)

MAX_PER_FEED = 25
MAX_BYTES = 15_000_000
SKIP_BLURBS = re.compile(r"^plus[,:]", re.I)    # WSJ newsletter roundups
SKIP_URLS = re.compile(r"wsj\.com/buyside/")    # WSJ shopping and affiliate pages
OPINION = re.compile(r"^opinion\b|/opinion/", re.I)


def clean(markup: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup or ""))
    return re.sub(r"\s+", " ", text).strip()


def strip_tracking(url: str) -> str:
    """Shorter links make coarser, easier-to-scan QR codes."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query)
             if not k.startswith("utm_") and k != "mod"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def unwanted(title: str, blurb: str, url: str, feed: Feed, settings: Settings) -> bool:
    lowered = title.lower()
    if any(phrase.lower() in lowered for phrase in settings.skip_phrases):
        return True
    if SKIP_BLURBS.search(blurb) or SKIP_URLS.search(url):
        return True
    opinion = OPINION.search(title) or OPINION.search(url)
    return bool(settings.skip_opinion and not feed.long_read and opinion)


def download(url: str) -> bytes:
    # Downloading first gives us a timeout, which feedparser lacks.
    request = urllib.request.Request(url, headers={"User-Agent": "daily-brief/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("feed is too large")
    return data


def parse_feed(data: bytes, feed: Feed, settings: Settings) -> list[Item]:
    parsed = feedparser.parse(data)
    if not parsed.entries:
        raise ValueError("no entries in feed")

    max_age = settings.long_read_max_age_hours if feed.long_read else settings.news_max_age_hours
    oldest = time.time() - max_age * 3600
    items: list[Item] = []
    for entry in parsed.entries:
        title, url = clean(entry.get("title", "")), entry.get("link", "")
        blurb = clean(entry.get("summary", ""))
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if not title or not is_web_url(url) or unwanted(title, blurb, url, feed, settings):
            continue
        if stamp and calendar.timegm(stamp) < oldest:
            continue
        # Only the blurb is printed. If a feed carries the article body,
        # its length is used to favor genuine long reads.
        body = " ".join(c.get("value", "") for c in entry.get("content", []))
        items.append(Item(title, blurb, strip_tracking(url),
                          feed, len(items), len(clean(body).split())))
        if len(items) == MAX_PER_FEED:
            break
    if not items:
        raise ValueError("feed has no recent items (it may be stale)")
    return items


def fetch_feed(feed: Feed, settings: Settings) -> list[Item]:
    return parse_feed(download(feed.url), feed, settings)


def fetch_all(settings: Settings) -> tuple[list[Item], list[str]]:
    """All items in feed order, plus the names of feeds that failed."""
    feeds = [f for f in settings.feeds if f.enabled]
    items: list[Item] = []
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [(feed, pool.submit(fetch_feed, feed, settings)) for feed in feeds]
        for feed, job in jobs:
            try:
                items += job.result()
            except Exception as error:  # one bad feed must not cost you the page
                log.warning("%s: %s", feed.name, error)
                failed.append(feed.name)
    return items, failed
