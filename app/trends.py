"""Turn the saved story counts into the numbers behind the Trends page."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.settings import Settings
from app.store import Store

PERIODS = {"day": "One day", "7": "7 days", "30": "30 days", "90": "90 days", "364": "One year"}
TOP_KEYWORDS = 20
RISING = 8
UNUSED_DAYS = 30
MIN_DAYS_SHOWN = 7          # so a new installation does not get one enormous bar


@dataclass
class Bar:
    label: str
    count: int
    share: float = 0.0      # of the tallest bar or the axis, 0 to 100


@dataclass
class Slot:
    """One day, or one week, of a topic chart."""
    label: str
    count: int | None       # None: nothing was counted


@dataclass
class Trends:
    period: str
    day: str                # the day shown when the period is one day
    printed: bool
    days: list[str]         # days with counts, newest first
    stories: int = 0
    matched: int = 0
    keywords: list[Bar] = field(default_factory=list)
    ticks: list[int] = field(default_factory=list)
    topics: list[tuple[str, list[Slot]]] = field(default_factory=list)
    topic_ticks: list[int] = field(default_factory=list)
    weekly: bool = False
    rising: list[tuple[str, int, int]] | None = None    # keyword, this week, last week
    publishers: list[Bar] = field(default_factory=list)
    unused: list[tuple[str, list[str]]] = field(default_factory=list)
    unused_days: int = 0


def ticks(highest: int) -> list[int]:
    """Whole, round axis values from 0 to at least `highest`, in at most five steps."""
    step, sizes = 1, (1, 2, 5)
    power = 0
    while step * 5 < highest:
        power += 1
        step = sizes[power % 3] * 10 ** (power // 3)
    return list(range(0, max(highest, 1) + step, step))[:-(-max(highest, 1) // step) + 1]


def count(rows: list[dict], what: str) -> Counter[str]:
    """Stories per keyword, topic or publisher. Spelling follows the most recent row."""
    names: dict[str, str] = {}
    totals: Counter[str] = Counter()
    for row in rows:
        for name in {n.casefold(): n for n in row[what]}.values():
            names[name.casefold()] = name
            totals[name.casefold()] += 1
    # Ties in alphabetical order, so the chart does not shuffle between visits.
    return Counter({names[k]: n for k, n in sorted(totals.items(), key=lambda p: (-p[1], p[0]))})


def bars(totals: Counter[str], top: int, limit: int | None = None) -> list[Bar]:
    return [Bar(name, n, 100 * n / top) for name, n in totals.most_common(limit)]


def short(day: date) -> str:
    return f"{day:%b} {day.day}"


def topic_slots(daily: Counter[tuple[str, str]], built: set[str], topic: str, start: date,
                end: date, step: int) -> list[Slot]:
    """`daily` counts stories by (day, topic); `built` holds the days that have any."""
    slots = []
    while start <= end:
        last = min(start + timedelta(days=step - 1), end)
        inside = [d for n in range((last - start).days + 1)
                  if (d := (start + timedelta(days=n)).isoformat()) in built]
        label = short(start) if step == 1 else f"{short(start)} to {short(last)}"
        slots.append(Slot(label, sum(daily[d, topic] for d in inside) if inside else None))
        start = last + timedelta(days=1)
    return slots


def build(store: Store, settings: Settings, today: date, period: str = "", day: str = "",
          scope: str = "") -> Trends:
    """Everything on the page. Unknown choices fall back to the defaults."""
    days = store.seen_days()
    period = period if period in PERIODS else "30"
    day = day if day in days else days[0] if days else ""
    printed = scope == "printed"
    result = Trends(period, day, printed, days)
    if not days:
        return result

    def load(start: date, end: date) -> list[dict]:
        rows = store.seen(start, end)
        for row in rows:
            row["counts"] = bool(row["printed"] if printed else row["is_new"])
        return rows

    def counted(rows: list[dict]) -> list[dict]:
        return [r for r in rows if r["counts"]]

    end = date.fromisoformat(day) if period == "day" else today
    length = 1 if period == "day" else int(period)
    rows = load(end - timedelta(days=length - 1), end)
    chosen = counted(rows)
    result.stories = len(chosen)
    result.matched = sum(bool(r["keywords"]) for r in chosen)

    keywords = count(chosen, "keywords")
    if keywords:
        result.ticks = ticks(max(keywords.values()))
        result.keywords = bars(keywords, result.ticks[-1], TOP_KEYWORDS)
    publishers = count([r for r in rows if r["printed"]], "publishers")
    if publishers:
        result.publishers = bars(publishers, max(publishers.values()))

    # A single day has no "over time", so show the month leading up to it.
    span = 30 if period == "day" else length
    result.weekly = span > 90
    first = date.fromisoformat(days[-1])
    start = end - timedelta(days=span - 1)
    if not result.weekly:
        start = max(start, min(first, end - timedelta(days=MIN_DAYS_SHOWN - 1)))
    history = rows if period != "day" else load(start, end)
    daily = Counter((r["day"], topic) for r in counted(history) for topic in r["topics"])
    built = {r["day"] for r in history}
    result.topics = [(t.name, topic_slots(daily, built, t.name, start, end,
                                          7 if result.weekly else 1))
                     for t in settings.topics]
    result.topic_ticks = ticks(max(
        (s.count or 0 for _, slots in result.topics for s in slots), default=0))

    week = timedelta(days=7)
    if first <= end - 2 * week + timedelta(days=1):
        now = count(counted(load(end - week + timedelta(days=1), end)), "keywords")
        before = count(counted(load(end - 2 * week + timedelta(days=1), end - week)), "keywords")
        before = Counter({k.casefold(): n for k, n in before.items()})
        rising = [(k, n, before[k.casefold()]) for k, n in now.items() if n > before[k.casefold()]]
        result.rising = sorted(rising, key=lambda r: r[2] - r[1])[:RISING]

    recent = load(today - timedelta(days=UNUSED_DAYS - 1), today)
    result.unused_days = len({r["day"] for r in recent})
    used = {k.casefold() for r in recent for k in r["keywords"]}
    result.unused = [(t.name, missing) for t in settings.topics
                     if (missing := [k for k in t.keywords if k.casefold() not in used])]
    return result
