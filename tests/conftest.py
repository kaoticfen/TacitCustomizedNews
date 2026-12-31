from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

import pytest

from app.brief import fetch
from app.brief.model import Item
from app.settings import Feed, Settings
from app.store import Store


def rss(entries, age_hours=1):
    """An RSS document from (title, blurb, link) tuples."""
    stamp = format_datetime(datetime.now(timezone.utc) - timedelta(hours=age_hours))
    items = "".join(
        f"<item><title>{escape(t)}</title><description>{escape(b)}</description>"
        f"<link>{escape(link)}</link><pubDate>{stamp}</pubDate></item>" for t, b, link in entries)
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'.encode()


NEWS = Feed(name="Paper A", publisher="A", url="https://a.example/rss")
OTHER = Feed(name="Paper B", publisher="B", url="https://b.example/rss")
LONG = Feed(name="Magazine", publisher="M", url="https://m.example/rss", long_read=True)

ENTRIES = {
    NEWS.url: [
        ("Storm closes mountain roads", "Snow fell overnight.", "https://a.example/1?utm_source=x"),
        ("OpenAI unveils new reasoning model today", "A new system.", "https://a.example/2"),
        ("Football club wins championship final", "They won.", "https://a.example/3"),
        ("Mayor opens renovated harbor bridge", "It is open.", "https://a.example/4"),
        ("Wordle hints for Thursday", "Hints.", "https://a.example/5"),
        ("Inflation cools as prices steady", "Prices rose slowly.", "https://a.example/6"),
    ],
    OTHER.url: [
        ("Museum attendance climbs", "More visitors.", "https://b.example/0"),
        ("New reasoning model unveiled by OpenAI", "Also covered.", "https://b.example/1"),
        ("Opinion | A bad idea", "Views.", "https://b.example/opinion/2"),
    ],
    LONG.url: [
        ("The garden in winter", "On plants.", "https://m.example/1"),
        ("What philosophers know about consciousness", "An essay.", "https://m.example/2"),
    ],
}


@pytest.fixture(autouse=True)
def no_outside_world(monkeypatch):
    """No test may reach a feed, a printer or the Claude API."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(fetch, "download", lambda url: rss(ENTRIES[url]))

    def blocked(*command, **_):
        raise AssertionError(f"unexpected command: {command}")
    monkeypatch.setattr("app.printers.run", blocked)


@pytest.fixture
def settings():
    return Settings(feeds=[NEWS, OTHER, LONG], timezone="America/New_York")


@pytest.fixture
def store(tmp_path, settings):
    store = Store(tmp_path)
    store.save_settings(settings)
    return store


@pytest.fixture
def item():
    def make(title, text="", feed=NEWS, position=0, url=None):
        return Item(title, text, url or f"https://x.example/{abs(hash((title, feed.name)))}",
                    feed, position)
    return make
