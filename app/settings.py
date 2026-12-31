"""Everything a user can configure, with defaults. Stored as JSON in SQLite."""

from __future__ import annotations

import os
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, available_timezones

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

THEMES = ("dark", "monokai", "cyberpunk")
CHARACTERS = ("shiba", "cat", "bunny")      # drawings in app/static/characters


def is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Feed(Model):
    name: Name                  # printed on the page
    publisher: Name             # feeds sharing a publisher count as ONE source
    url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
    weight: float = Field(1.0, ge=0, le=5)
    long_read: bool = False     # True: feeds the long-read slot, not the news
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def web_only(cls, url: str) -> str:
        if not is_web_url(url):
            raise ValueError("must be an http:// or https:// address")
        return url


class Topic(Model):
    name: Name
    weight: float = Field(2.0, ge=0, le=5)
    # Whole words, any case, simple plurals included.
    keywords: list[Phrase] = Field(min_length=1, max_length=100)


_NYT = "https://rss.nytimes.com/services/xml/rss/nyt/"
_WSJ = "https://feeds.content.dowjones.io/public/rss/"
_ATL = "https://www.theatlantic.com/feed/channel/"


def default_feeds() -> list[Feed]:
    return [
        Feed(name="NYT", publisher="NYT", url=_NYT + "HomePage.xml"),
        Feed(name="NYT Technology", publisher="NYT", url=_NYT + "Technology.xml"),
        Feed(name="NYT Economy", publisher="NYT", url=_NYT + "Economy.xml"),
        Feed(name="WSJ World", publisher="WSJ", url=_WSJ + "RSSWorldNews"),
        Feed(name="WSJ Markets", publisher="WSJ", url=_WSJ + "RSSMarketsMain"),
        Feed(name="WSJ Tech", publisher="WSJ", url=_WSJ + "RSSWSJD"),
        Feed(name="WSJ Economy", publisher="WSJ", url=_WSJ + "socialeconomyfeed"),
        Feed(name="The Atlantic Tech", publisher="The Atlantic", url=_ATL + "technology/",
             long_read=True),
        Feed(name="The Atlantic Ideas", publisher="The Atlantic", url=_ATL + "ideas/",
             long_read=True),
    ]


def default_topics() -> list[Topic]:
    return [
        Topic(name="AI", weight=2.5, keywords=[
            "AI", "A.I.", "artificial intelligence", "machine learning", "chatbot",
            "large language model", "OpenAI", "ChatGPT", "Anthropic", "Claude", "DeepMind",
            "Gemini", "Nvidia", "superintelligence", "data center"]),
        Topic(name="Tech", weight=1.5, keywords=[
            "tech", "technology", "software", "semiconductor", "chip", "chipmaker", "startup",
            "Silicon Valley", "Google", "Apple", "Microsoft", "Meta", "Amazon", "robot",
            "robotics", "cybersecurity", "smartphone", "social media", "quantum computing"]),
        Topic(name="Philosophy", weight=2.5, keywords=[
            "philosophy", "philosopher", "philosophical", "ethics", "ethical", "morality",
            "moral", "consciousness", "free will", "meaning of life", "stoicism",
            "existentialism", "epistemology", "metaphysics", "Aristotle", "Plato", "Kant",
            "Nietzsche"]),
        Topic(name="Economics", weight=2.0, keywords=[
            "economy", "economies", "economic", "economics", "economist", "inflation",
            "Federal Reserve", "the Fed", "interest rate", "recession", "tariff", "GDP",
            "unemployment", "jobs report", "labor market", "central bank", "consumer spending",
            "trade deficit", "monetary policy", "productivity"]),
    ]


def default_timezone() -> str:
    zone = os.environ.get("TZ", "").strip()
    return zone if zone in available_timezones() else "UTC"


class Settings(Model):
    title: Name = "Daily Brief"
    character_enabled: bool = True      # a small drawing beside the printed title
    character: Literal["shiba", "cat", "bunny"] = "shiba"
    theme: Literal["dark", "monokai", "cyberpunk"] = "dark"

    feeds: list[Feed] = Field(default_factory=default_feeds, min_length=1, max_length=60)
    topics: list[Topic] = Field(default_factory=default_topics, max_length=30)
    # Stories whose title contains any of these never make the page.
    skip_phrases: list[Phrase] = Field(default_factory=lambda: [
        "wordle", "connections hint", "connections hints", "spelling bee", "crossword",
        "corrections:", "quotation of the day", "market talk", "morning risk report",
    ], max_length=200)
    skip_opinion: bool = True   # does not apply to long-read feeds
    max_off_topic: int = Field(2, ge=0, le=20)

    schedule_enabled: bool = True
    schedule_time: str = "05:30"
    schedule_days: list[Annotated[int, Field(ge=0, le=6)]] = [0, 1, 2, 3, 4, 5, 6]  # Monday is 0
    timezone: str = Field(default_factory=default_timezone)

    auto_print: bool = True
    printer: str = ""           # name of a printer added on the Printers page
    paper: Literal["Letter", "A4"] = "Letter"

    top_count: int = Field(3, ge=0, le=6)
    brief_count: int = Field(6, ge=0, le=16)
    top_words: int = Field(45, ge=10, le=120)
    brief_words: int = Field(20, ge=5, le=80)
    long_read_words: int = Field(40, ge=10, le=120)

    news_max_age_hours: int = Field(36, ge=1, le=336)
    long_read_max_age_hours: int = Field(168, ge=1, le=1440)
    no_repeat_days: int = Field(7, ge=0, le=60)
    retention_days: int = Field(365, ge=1, le=3650)

    llm_enabled: bool = True    # only has an effect when ANTHROPIC_API_KEY is set
    llm_model: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:@/-]{1,100}$")] = \
        "claude-haiku-5-5"

    @field_validator("schedule_time")
    @classmethod
    def clock_time(cls, value: str) -> str:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("must be a 24-hour time such as 05:30")
        return value

    @field_validator("schedule_days")
    @classmethod
    def tidy_days(cls, days: list[int]) -> list[int]:
        return sorted(set(days))

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        if value not in available_timezones():
            raise ValueError("is not a known time zone, for example America/New_York")
        return value

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
