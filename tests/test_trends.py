"""Counting stories and the numbers behind the charts."""

from datetime import date, timedelta

import pytest

from app import trends
from app.pipeline import Pipeline
from app.settings import Topic

TODAY = date(2026, 12, 31)


def row(link, keywords=(), topics=(), publishers=("A",), printed=False):
    return {"links": [link], "keywords": list(keywords), "topics": list(topics),
            "publishers": list(publishers), "printed": printed}


def ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


@pytest.fixture
def chart(store, settings):
    settings = settings.model_copy(update={"topics": [
        Topic(name="AI", keywords=["AI", "robot"]), Topic(name="Money", keywords=["bank"])]})
    return lambda **choice: trends.build(store, settings, TODAY, **choice)


def pairs(bars):
    return [(b.label, b.count) for b in bars]


def test_empty(chart):
    assert chart().days == [] and chart().keywords == []


def test_a_story_counts_only_on_its_first_day(store, chart):
    store.save_seen(ago(1), [row("1", ["AI"]), row("2", ["bank"])])
    store.save_seen(ago(0), [row("1", ["AI"], printed=True), row("3", ["AI"])])
    assert pairs(chart(period="7").keywords) == [("AI", 2), ("bank", 1)]
    assert pairs(chart(period="day").keywords) == [("AI", 1)]
    # Printed on its second day in the feed: still counts as printed.
    assert pairs(chart(period="7", scope="printed").keywords) == [("AI", 1)]
    assert pairs(chart(period="day", day=ago(1)).keywords) == [("AI", 1), ("bank", 1)]


def test_rebuilding_replaces_the_day(store, chart):
    store.save_seen(ago(0), [row("1", ["AI"]), row("2", ["AI"])])
    store.save_seen(ago(0), [row("1", ["AI"])])
    assert pairs(chart().keywords) == [("AI", 1)]


def test_old_counts_expire(store):
    store.save_seen(ago(366), [row("1")])
    store.save_seen(ago(365), [row("2")])
    store.delete_expired(TODAY, 365)
    assert store.seen_days() == [ago(365)]


def test_topics_show_gaps_and_zeros(store, chart):
    store.save_seen(ago(3), [row("1", topics=["AI"]), row("2", topics=["AI", "Money"])])
    store.save_seen(ago(0), [row("3")])
    result = chart(period="7")
    counts = {name: [s.count for s in slots] for name, slots in result.topics}
    assert counts == {"AI": [None, None, None, 2, None, None, 0],
                      "Money": [None, None, None, 1, None, None, 0]}


def test_year_is_weekly(store, chart):
    store.save_seen(ago(363), [row("1", topics=["AI"])])
    store.save_seen(ago(6), [row("2", topics=["AI"])])
    store.save_seen(ago(0), [row("3", topics=["AI"])])
    slots = chart(period="364").topics[0][1]
    assert len(slots) == 52 and slots[0].count == 1 and slots[-1].count == 2


def test_rising_needs_two_weeks(store, chart):
    store.save_seen(ago(12), [row("1", ["bank"])])
    assert chart().rising is None
    store.save_seen(ago(13), [row("2", ["AI"]), row("3", ["bank"])])
    store.save_seen(ago(2), [row(f"n{i}", ["AI"]) for i in range(3)] + [row("r", ["robot"])])
    assert chart().rising == [("AI", 3, 1), ("robot", 1, 0)]


def test_publishers_are_always_printed_ones(store, chart):
    store.save_seen(ago(0), [row("1", publishers=["A", "B"], printed=True), row("2")])
    assert pairs(chart().publishers) == [("A", 1), ("B", 1)]


def test_unused_keywords(store, chart):
    store.save_seen(ago(40), [row("1", ["robot"])])
    store.save_seen(ago(1), [row("2", ["ai"])])
    result = chart()
    assert result.unused == [("AI", ["robot"]), ("Money", ["bank"])] and result.unused_days == 1


@pytest.mark.parametrize("highest, expected", [
    (0, [0, 1]), (1, [0, 1]), (5, [0, 1, 2, 3, 4, 5]), (6, [0, 2, 4, 6]), (7, [0, 2, 4, 6, 8]),
    (23, [0, 5, 10, 15, 20, 25]), (120, [0, 50, 100, 150]),
])
def test_axis(highest, expected):
    assert trends.ticks(highest) == expected


def test_failed_counting_does_not_lose_the_brief(store, monkeypatch):
    def fail(*_):
        raise OSError("disk full")
    monkeypatch.setattr(store, "save_seen", fail)
    day = Pipeline(store).run(print_after=False)
    assert store.report(day) and store.seen_days() == []


def test_build_marks_printed_stories(store):
    day = date.fromisoformat(Pipeline(store).run(print_after=False))
    rows = store.seen(day, day)
    assert sum(r["printed"] for r in rows) == len(store.report(day.isoformat())["stories"])
    assert any("OpenAI" in r["keywords"] and len(r["publishers"]) == 2 for r in rows)
