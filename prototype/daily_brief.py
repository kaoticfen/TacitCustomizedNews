#!/usr/bin/env python3
"""Daily one-page news brief: RSS -> dedupe -> rank -> [LLM hook] -> PDF -> lp.

    daily_brief.py              build the page and print it
    daily_brief.py --no-print   build the PDF only (use this while tuning)
"""

from __future__ import annotations

import argparse
import calendar
import copy
import html
import json
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import segno
from jinja2 import Environment, FileSystemLoader
from rapidfuzz import fuzz
from weasyprint import HTML

# ---------------------------------------------------------------- settings ---


@dataclass(frozen=True)
class Feed:
    name: str               # printed on the page
    publisher: str          # feeds sharing a publisher count as ONE source
    url: str
    weight: float = 1.0     # raise or lower a whole feed
    long_read: bool = False  # True: feeds the long-read slot, not the news


FEEDS = [
    Feed("NYT", "NYT", "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"),
    Feed("WSJ World", "WSJ", "https://feeds.content.dowjones.io/public/rss/RSSWorldNews"),
    Feed("WSJ Markets", "WSJ", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain"),
    Feed("The Atlantic", "The Atlantic", "https://www.theatlantic.com/feed/all/", long_read=True),
    # Add yours:
    # Feed("BBC World", "BBC", "https://feeds.bbci.co.uk/news/world/rss.xml"),
]

# Topic -> weight. Whole words, any case, simple plurals included.
# These are starter values: replace them with your own.
KEYWORDS = {
    "higher education": 2.0,
    "university": 1.0,
    "National Science Foundation": 2.0,
    "NSF": 2.0,
    "artificial intelligence": 1.5,
    "AI": 1.5,
    "Arkansas": 2.0,
}

# Items matching any of these never make the page.
SKIP_TITLES = re.compile(
    r"\b(wordle|connections hints?|spelling bee|crossword|corrections:|quotation of the day"
    r"|market talk|morning risk report)", re.I
)
SKIP_BLURBS = re.compile(r"^plus[,:]", re.I)    # WSJ newsletter roundups
SKIP_URLS = re.compile(r"wsj\.com/buyside/")    # WSJ shopping and affiliate pages
SKIP_OPINION = True                             # False: let opinion pieces compete as news
OPINION = re.compile(r"^opinion\b|/opinion/", re.I)

PRINTER = ""                # "" = default printer; `lpstat -p` lists names
PAPER = "Letter"            # or "A4"

TOP_COUNT, TOP_WORDS = 3, 45
BRIEF_COUNT, BRIEF_WORDS = 6, 20
LONG_READ_WORDS = 40

MAX_PER_FEED = 25
NEWS_MAX_AGE_HOURS = 36
LONG_READ_MAX_AGE_HOURS = 7 * 24
NO_REPEAT_DAYS = 7          # do not print the same link again within this window

SIMILARITY = 72             # 0-100; lower merges more stories
MIN_SHARED_WORDS = 3        # guards against merging on one or two common words

POSITION_POINTS = 3.0       # top of a feed; falls to 0 at MAX_PER_FEED
KEYWORD_POINTS_CAP = 4.0
EXTRA_SOURCE_POINTS = 2.5   # for each additional publisher

HERE = Path(__file__).resolve().parent
TEMPLATE = "daily_brief.html.j2"
OUT_DIR = Path.home() / "daily-brief"
HISTORY = OUT_DIR / "history.json"

# -------------------------------------------------------------- data types ---


@dataclass
class Item:
    """One article from one feed."""
    title: str
    text: str
    url: str
    feed: Feed
    position: int
    words: int = 0          # article length, when the feed reveals it


@dataclass
class Story:
    """One or more Items about the same event. `items[0]` is the lead."""
    items: list[Item]
    score: float = 0.0
    headline: str = ""
    text: str = ""

    @property
    def lead(self) -> Item:
        return self.items[0]

    @property
    def publishers(self) -> list[str]:
        return list(dict.fromkeys(i.feed.publisher for i in self.items))

    @property
    def source(self) -> str:
        others = [p for p in self.publishers if p != self.lead.feed.publisher]
        return self.lead.feed.name + (f" (also {', '.join(others)})" if others else "")


@dataclass
class Page:
    top: list[Story]
    briefs: list[Story]
    long_read: Story | None
    failed: list[str] = field(default_factory=list)


def log(message: str) -> None:
    print(message, file=sys.stderr)


# ------------------------------------------------------------------- fetch ---


def clean(markup: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup or ""))
    return re.sub(r"\s+", " ", text).strip()


def strip_tracking(url: str) -> str:
    """Shorter links make coarser, easier-to-scan QR codes."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query)
             if not k.startswith("utm_") and k != "mod"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def unwanted(title: str, blurb: str, url: str, feed: Feed) -> bool:
    if SKIP_TITLES.search(title) or SKIP_BLURBS.search(blurb) or SKIP_URLS.search(url):
        return True
    opinion = OPINION.search(title) or OPINION.search(url)
    return bool(SKIP_OPINION and not feed.long_read and opinion)


def fetch_feed(feed: Feed) -> list[Item]:
    # Downloading first gives us a timeout, which feedparser lacks.
    request = urllib.request.Request(feed.url, headers={"User-Agent": "daily-brief/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        parsed = feedparser.parse(response.read())
    if not parsed.entries:
        raise ValueError("no entries in feed")

    max_age = LONG_READ_MAX_AGE_HOURS if feed.long_read else NEWS_MAX_AGE_HOURS
    oldest = time.time() - max_age * 3600
    items: list[Item] = []
    for entry in parsed.entries:
        title, url = clean(entry.get("title", "")), entry.get("link", "")
        blurb = clean(entry.get("summary", ""))
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if not title or not url or unwanted(title, blurb, url, feed):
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


def fetch_newsletters() -> list[Item]:
    """Optional: return newsletters as Items, e.g. read over IMAP.

    Put the full newsletter in Item.text; refine() below can condense it,
    and layout trims whatever is left to the word limit.
    """
    return []


def fetch_all() -> tuple[list[Item], list[str]]:
    items, failed = [], []
    for feed in FEEDS:
        try:
            items += fetch_feed(feed)
        except Exception as error:  # one bad feed must not cost you the page
            log(f"{feed.name}: {error}")
            failed.append(feed.name)
    return items + fetch_newsletters(), failed


# ----------------------------------------------------------------- history ---


def load_history() -> dict[str, list[str]]:
    try:
        history = json.loads(HISTORY.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    cutoff = (date.today() - timedelta(days=NO_REPEAT_DAYS)).isoformat()
    return {day: urls for day, urls in history.items() if day >= cutoff}


def save_history(history: dict[str, list[str]], page: Page) -> None:
    stories = page.top + page.briefs + ([page.long_read] if page.long_read else [])
    history[date.today().isoformat()] = [i.url for s in stories for i in s.items]
    HISTORY.write_text(json.dumps(history, indent=1))


# --------------------------------------------------------- dedupe and rank ---

STOPWORDS = set(
    "a an and are as at be but by for from has have how in is it its new of on or over "
    "says say that the their this to up was what when who why will with after amid".split()
)


def title_words(title: str) -> set[str]:
    title = re.sub(r"['’]s\b", "", title.lower())
    return {w for w in re.findall(r"\w+", title) if w not in STOPWORDS}


def same_story(a: Item, b: Item) -> bool:
    if a.url == b.url:
        return True
    words_a, words_b = title_words(a.title), title_words(b.title)
    if words_a == words_b:
        return True
    if len(words_a & words_b) < MIN_SHARED_WORDS:
        return False
    return fuzz.token_set_ratio(" ".join(words_a), " ".join(words_b)) >= SIMILARITY


def group(items: list[Item]) -> list[Story]:
    stories: list[Story] = []
    for item in items:
        for story in stories:
            if any(same_story(item, other) for other in story.items):
                story.items.append(item)
                break
        else:
            stories.append(Story([item]))
    for story in stories:
        # Lead: a news item with a blurb, highest in its feed.
        story.items.sort(key=lambda i: (i.feed.long_read, not i.text, i.position))
        story.headline, story.text = story.lead.title, story.lead.text
    return stories


KEYWORD_PATTERNS = [
    (re.compile(rf"\b{re.escape(k)}(?:s|es)?\b", re.I), w) for k, w in KEYWORDS.items()
]


def score(story: Story) -> float:
    position = max(i.feed.weight * (1 - i.position / MAX_PER_FEED) for i in story.items)
    titles = " ".join(i.title for i in story.items)
    blurbs = " ".join(i.text for i in story.items)
    keywords = sum(
        weight if pattern.search(titles) else weight / 2 if pattern.search(blurbs) else 0
        for pattern, weight in KEYWORD_PATTERNS
    )
    long_article = story.lead.feed.long_read and story.lead.words >= 1500
    return (
        POSITION_POINTS * position
        + min(keywords, KEYWORD_POINTS_CAP)
        + EXTRA_SOURCE_POINTS * (len(story.publishers) - 1)
        + (2.0 if long_article else 0.0)
    )


def rank(stories: list[Story]) -> list[Story]:
    for story in stories:
        story.score = score(story)
    return sorted(stories, key=lambda s: s.score, reverse=True)


# ------------------------------------------------------- optional LLM step ---


def refine(stories: list[Story]) -> list[Story]:
    """LLM HOOK. Runs after ranking, before layout. Currently does nothing.

    Input is every story, best first. Return a list in the order you want.
    Things to do here later:
      * merge: move one story's `items` into another and drop the empty one
        (this catches same-event stories whose headlines share few words)
      * condense: rewrite `story.text`, and `story.headline` if you like
    Send only the first 20 or so stories to keep it cheap. If this raises,
    the page is built from the unrefined list. Layout enforces word limits.
    """
    return stories


# ------------------------------------------------------------------ layout ---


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


def choose(stories: list[Story], failed: list[str]) -> Page:
    news = [s for s in stories if not s.lead.feed.long_read]
    long_reads = [s for s in stories if s.lead.feed.long_read]
    return Page(news[:TOP_COUNT], news[TOP_COUNT:TOP_COUNT + BRIEF_COUNT],
                long_reads[0] if long_reads else None, failed)


def render(page: Page):
    """Lay out the page, dropping the lowest-ranked brief until it fits."""
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True)
    env.filters.update(trim=trim, qr=qr)
    template = env.get_template(TEMPLATE)
    while True:
        markup = template.render(
            page=page, paper=PAPER, today=date.today(),
            top_words=TOP_WORDS, brief_words=BRIEF_WORDS, long_words=LONG_READ_WORDS,
        )
        document = HTML(string=markup, base_url=str(HERE)).render()
        if len(document.pages) == 1:
            return document
        if not page.briefs:
            log("Still over one page with no briefs left; keeping page 1 only.")
            return document.copy(document.pages[:1])
        dropped = page.briefs.pop()
        log(f"Over one page; dropped: {dropped.headline}")


def send_to_printer(pdf: Path) -> None:
    command = ["lp", "-t", pdf.stem, "-o", f"media={PAPER}", "-o", "sides=one-sided"]
    if PRINTER:
        command += ["-d", PRINTER]
    subprocess.run([*command, "--", str(pdf)], check=True)


# -------------------------------------------------------------------- main ---


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and print the daily brief.")
    parser.add_argument("--no-print", action="store_true",
                        help="write the PDF only; do not print or record history")
    args = parser.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    items, failed = fetch_all()
    history = load_history()
    today = date.today().isoformat()
    printed = {u for day, urls in history.items() if day != today for u in urls}
    stories = rank(group([i for i in items if i.url not in printed]))
    if not stories:
        log("Nothing to print: every feed failed or had nothing new.")
        return 1

    try:
        stories = refine(copy.deepcopy(stories))
    except Exception as error:
        log(f"refine() failed, using unrefined stories: {error}")

    page = choose(stories, failed)
    document = render(page)
    pdf = OUT_DIR / f"brief-{today}.pdf"
    document.write_pdf(pdf)

    if args.no_print:
        print(pdf)
    else:
        send_to_printer(pdf)
        save_history(history, page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
