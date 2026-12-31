"""Merge duplicate coverage, score stories and pick the ones for the page."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from app.brief.fetch import MAX_PER_FEED
from app.brief.model import Item, Page, Story
from app.settings import Settings, Topic

SIMILARITY = 72             # 0-100; lower merges more stories
MIN_SHARED_WORDS = 3        # guards against merging on one or two common words

POSITION_POINTS = 3.0       # top of a feed; falls to 0 at MAX_PER_FEED
TOPIC_POINTS_CAP = 6.0
EXTRA_SOURCE_POINTS = 2.5   # for each additional publisher
LONG_ARTICLE_POINTS = 2.0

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
    if words_a and words_a == words_b:
        return True
    if len(words_a & words_b) < MIN_SHARED_WORDS:
        return False
    return fuzz.token_set_ratio(" ".join(sorted(words_a)), " ".join(sorted(words_b))) >= SIMILARITY


def choose_lead(story: Story) -> None:
    # Lead: a news item with a blurb, highest in its feed.
    story.items.sort(key=lambda i: (i.feed.long_read, not i.text, i.position))
    story.headline, story.text = story.lead.title, story.lead.text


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
        choose_lead(story)
    return stories


def keyword_pattern(*keywords: str) -> re.Pattern[str]:
    # Lookarounds rather than \b, so keywords may end in punctuation ("A.I.").
    words = "|".join(re.escape(k) for k in keywords)
    return re.compile(rf"(?<!\w)(?:{words})(?:s|es)?(?!\w)", re.I)


def topic_pattern(topic: Topic) -> re.Pattern[str]:
    return keyword_pattern(*topic.keywords)


def find_keywords(stories: list[Story], topics: list[Topic]) -> None:
    """Set each story's matching keywords: once each, whichever topics list them."""
    patterns = {k.casefold(): (k, keyword_pattern(k)) for t in topics for k in t.keywords}
    for story in stories:
        text = "\n".join(f"{i.title}\n{i.text}" for i in story.items)
        story.keywords = [k for k, pattern in patterns.values() if pattern.search(text)]


def score(story: Story, patterns: list[tuple[Topic, re.Pattern[str]]]) -> None:
    """Set the story's topics and score."""
    position = max(i.feed.weight * (1 - i.position / MAX_PER_FEED) for i in story.items)
    titles = " ".join(i.title for i in story.items)
    blurbs = " ".join(i.text for i in story.items)
    points = 0.0
    story.topics = []
    for topic, pattern in patterns:
        found = 1.0 if pattern.search(titles) else 0.5 if pattern.search(blurbs) else 0.0
        if found:
            story.topics.append(topic.name)
            points += topic.weight * found
    long_article = story.lead.feed.long_read and story.lead.words >= 1500
    story.score = (
        POSITION_POINTS * position
        + min(points, TOPIC_POINTS_CAP)
        + EXTRA_SOURCE_POINTS * (len(story.publishers) - 1)
        + (LONG_ARTICLE_POINTS if long_article else 0.0)
    )


def rank(stories: list[Story], settings: Settings) -> list[Story]:
    """Best first. Stories matching a topic always come before those that do not."""
    patterns = [(t, topic_pattern(t)) for t in settings.topics]
    for story in stories:
        score(story, patterns)
    find_keywords(stories, settings.topics)
    return order(stories)


def order(stories: list[Story]) -> list[Story]:
    return sorted(stories, key=lambda s: (bool(s.topics), s.score), reverse=True)


def choose(stories: list[Story], failed: list[str], settings: Settings) -> Page:
    news = [s for s in stories if not s.lead.feed.long_read]
    long_reads = [s for s in stories if s.lead.feed.long_read]
    if settings.topics:     # with no topics set up, everything is general news
        off_topic = [s for s in news if not s.topics][:settings.max_off_topic]
        news = [s for s in news if s.topics] + off_topic
    top, briefs = settings.top_count, settings.brief_count
    return Page(news[:top], news[top:top + briefs],
                long_reads[0] if long_reads else None, failed)
