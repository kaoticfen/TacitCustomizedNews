import io
from datetime import date

import pytest
from conftest import ENTRIES, LONG, NEWS, OTHER, rss
from pypdf import PdfReader

from app.brief import fetch, rank, refine, render
from app.brief.model import Page, Story
from app.pipeline import make_page
from app.settings import CHARACTERS, Settings, Topic


def headlines(stories):
    return [s.headline for s in stories]


def test_fetch_filters_and_cleans(settings):
    items = fetch.parse_feed(rss(ENTRIES[NEWS.url]), NEWS, settings)
    assert items[0].url == "https://a.example/1"            # tracking removed
    assert "Wordle hints for Thursday" not in [i.title for i in items]
    assert [i.title for i in fetch.parse_feed(rss(ENTRIES[OTHER.url]), OTHER, settings)] == [
        "Museum attendance climbs", "New reasoning model unveiled by OpenAI"]           # opinion removed


def test_fetch_ignores_unsafe_links_and_old_items(settings):
    with pytest.raises(ValueError, match="no recent"):
        fetch.parse_feed(rss([("Bad", "", "javascript:alert(1)")]), NEWS, settings)
    old = rss([("Old news", "", "https://a.example/1")], age_hours=48)
    with pytest.raises(ValueError, match="no recent"):
        fetch.parse_feed(old, NEWS, settings)
    assert fetch.parse_feed(old, LONG, settings)            # long reads may be older


def test_one_bad_feed_is_reported_not_fatal(settings, monkeypatch):
    def download(url):
        if url == OTHER.url:
            raise OSError("down")
        return rss(ENTRIES[url])
    monkeypatch.setattr(fetch, "download", download)
    items, failed = fetch.fetch_all(settings)
    assert failed == ["Paper B"] and items


def test_same_event_is_merged_across_publishers(settings):
    items, _ = fetch.fetch_all(settings)
    story = next(s for s in rank.group(items) if "OpenAI" in s.headline)
    assert story.publishers == ["A", "B"]
    assert story.source == "Paper A (also B)"


def test_different_events_are_not_merged(item):
    stories = rank.group([item("Fed raises interest rates"), item("Fed chair raises concerns")])
    assert len(stories) == 2


@pytest.mark.parametrize("keyword, title, match", [
    ("AI", "New AI rules", True), ("AI", "AIs compete", True), ("AI", "Rain in Spain", False),
    ("A.I.", "How A.I. changes work", True), ("chip", "Chips are scarce", True),
    ("chip", "A chipper mood", False),
])
def test_keywords_match_whole_words(keyword, title, match):
    pattern = rank.topic_pattern(Topic(name="T", keywords=[keyword]))
    assert bool(pattern.search(title)) is match


def test_topics_come_before_a_top_position(settings):
    page, _ = make_page(settings, set())
    assert headlines(page.top)[:2] == ["OpenAI unveils new reasoning model today",
                                       "Inflation cools as prices steady"]
    assert page.long_read.headline == "What philosophers know about consciousness"


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_off_topic_limit(settings, limit):
    page, _ = make_page(settings.model_copy(update={"max_off_topic": limit}), set())
    assert sum(not s.topics for s in page.top + page.briefs) == limit


def test_no_topics_means_general_news(settings):
    page, _ = make_page(settings.model_copy(update={"topics": [], "max_off_topic": 0}), set())
    assert page.top[0].headline == "OpenAI unveils new reasoning model today"   # two publishers
    assert len(page.top + page.briefs) == 6


def test_used_links_are_left_out(settings):
    page, _ = make_page(settings, {"https://a.example/6"})
    assert "Inflation cools as prices steady" not in headlines(page.top + page.briefs)


def test_each_keyword_counts_once_per_story(item):
    topics = [Topic(name="A", keywords=["AI", "chip"]), Topic(name="B", keywords=["ai", "bank"])]
    stories = [Story([item("AI chips", "More AI chips"), item("Banks like A.I.", feed=OTHER)]),
               Story([item("Rain")])]
    rank.find_keywords(stories, topics)
    assert [k.casefold() for k in stories[0].keywords] == ["ai", "chip", "bank"]
    assert stories[1].keywords == []


def test_found_covers_more_than_the_page(settings):
    page, _ = make_page(settings.model_copy(update={"top_count": 1, "brief_count": 0}), set())
    assert len(page.found) > len(page.sections())


# --- layout ---

@pytest.mark.parametrize("name", CHARACTERS)
def test_character(settings, item, name):
    def images(**change):
        page = Page([Story([item("A")], headline="A", text="b")], [], None)
        pdf = render.render(page, settings.model_copy(update=change), date(2026, 12, 31))
        return pdf, render.character(settings.model_copy(update=change))
    on, drawing = images(character=name)
    off, nothing = images(character=name, character_enabled=False)
    assert drawing.startswith("data:image/svg+xml") and nothing == ""
    assert len(on) > len(off)

@pytest.mark.parametrize("paper", ["Letter", "A4"])
def test_page_always_fits(settings, item, paper):
    def story(n, feed=NEWS):
        return Story([item(f"Story {n} " + "with a long headline " * 5, feed=feed)],
                     headline=f"Story {n} " + "with a long headline " * 5, text="word " * 200)
    page = Page([story(i) for i in range(6)], [story(i) for i in range(6, 22)], story(99, LONG),
                ["Some Feed"])
    settings = settings.model_copy(update={"paper": paper, "top_words": 120, "brief_words": 80,
                                            "title": "Long title " * 7})
    pdf = PdfReader(io.BytesIO(render.render(page, settings, date(2026, 12, 31))))
    assert len(pdf.pages) == 1
    text = pdf.pages[0].extract_text()
    assert "December 31, 2026" in text and "Some Feed" in text
    assert len(page.briefs) < 16        # `page` holds only what was printed


def test_markup_in_feeds_is_escaped(settings, item):
    title = "<img src='file:///etc/passwd'> & more"
    page = Page([Story([item(title)], headline=title, text="<script>")], [], None)
    pdf = PdfReader(io.BytesIO(render.render(page, settings, date(2026, 12, 31))))
    assert "<img" in pdf.pages[0].extract_text()


def test_trim():
    assert render.trim("short text", 5) == "short text"
    assert render.trim("One two three four. Five six seven eight nine", 5) == "One two three four."
    assert render.trim("a b c d e f g h i j", 5) == "a b c d e…"


# --- Claude step ---

def answer(**changes):
    return refine.RefinedStory(**{"id": 0, "duplicates": [], "topics": ["AI"], "relevance": 5,
                                  "summary": "Short.", **changes})


def test_refine_is_off_without_a_key(settings, monkeypatch):
    assert not refine.available(settings)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert refine.available(settings)
    assert not refine.available(settings.model_copy(update={"llm_enabled": False}))


def test_refine_merges_reorders_and_condenses(settings, item):
    stories = [Story([item("A")], headline="A"), Story([item("B", feed=OTHER)], headline="B"),
               Story([item("C", "kept")], headline="C", text="kept")]
    result = refine.apply(stories, refine.Refined(stories=[
        answer(id=0, duplicates=[1], relevance=1), answer(id=2, relevance=9, summary="")]), settings)
    assert headlines(result) == ["C", "A"]
    assert result[0].text == "kept" and result[1].text == "Short."
    assert result[1].publishers == ["A", "B"]
    assert len(stories[0].items) == 1       # the input is untouched


def test_refine_ignores_nonsense(settings, item):
    stories = [Story([item("A")], headline="A"), Story([item("B")], headline="B")]
    result = refine.apply(stories, refine.Refined(stories=[
        answer(id=0, duplicates=[0, 7, -1], topics=["Made up"]), answer(id=0), answer(id=99)]),
        settings)
    assert headlines(result) == ["A", "B"]      # forgotten stories survive
    assert result[0].topics == [] and len(result[0].items) == 1


def test_refine_failure_falls_back_to_keywords(settings, monkeypatch):
    plain, _ = make_page(settings, set())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    def fail(*_):
        raise TimeoutError
    monkeypatch.setattr(refine, "ask_claude", fail)
    page, note = make_page(settings, set())
    assert headlines(page.top) == headlines(plain.top)
    assert "keyword ranking was used" in note


def test_claude_request_shape(settings, monkeypatch):
    """The real SDK must accept our arguments and parse the reply."""
    import anthropic
    import httpx2

    seen = {}

    def reply(request):
        import json
        seen.update(json.loads(request.content))
        body = '{"stories": [{"id": 0, "duplicates": [], "topics": ["AI"], "relevance": 7, "summary": "S"}]}'
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": seen["model"],
            "content": [{"type": "thinking", "thinking": "", "signature": "x"},
                        {"type": "text", "text": body}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})
    real = anthropic.Anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(
        api_key="x", http_client=httpx2.Client(transport=httpx2.MockTransport(reply)), **kw))
    refined = refine.ask_claude("{}", settings)
    assert refined.stories[0].relevance == 7
    assert seen["model"] == "claude-haiku-5-5"
    assert seen["output_config"]["effort"] == "low"
    assert seen["output_config"]["format"]["type"] == "json_schema"


def test_default_settings_are_valid():
    settings = Settings()
    assert Settings.model_validate(settings.model_dump()) == settings
    assert settings.schedule_time == "05:30" and settings.retention_days == 365
