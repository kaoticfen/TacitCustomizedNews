"""Data passed between the stages of a build."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.settings import Feed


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
    topics: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)   # those that matched, for Trends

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
    found: list[Story] = field(default_factory=list)    # everything ranked, printed or not

    def sections(self) -> list[tuple[str, Story]]:
        return ([("top", s) for s in self.top] + [("brief", s) for s in self.briefs]
                + ([("long_read", self.long_read)] if self.long_read else []))
