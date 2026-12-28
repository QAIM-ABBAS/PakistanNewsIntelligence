"""Unit tests for the fake source, AI provider and publisher."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.ai.base import ArticleForScoring, ArticleForWriting, SummaryDraft
from app.ai.fake import FakeAIProvider
from app.core.categories import Category
from app.core.statuses import BodyOrigin
from app.publishing.base import OutgoingMessage
from app.publishing.fake import FakePublisher
from app.sources.base import RawItem
from app.sources.config import SourceConfig
from app.sources.fake import FakeSource

CONFIG = SourceConfig(
    id="fake-fa",
    name="Fake News",
    type="rss",
    url="https://example.test/rss",
    language="fa",
    enabled=True,
)

ARTICLE = ArticleForWriting(
    title="خبر آزمایشی",
    body="متن کامل خبر آزمایشی.",
    body_origin=BodyOrigin.FEED,
    source_name="Fake News",
    language="fa",
    url="https://example.test/news/1",
)


def test_fake_source_returns_configured_items() -> None:
    published = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
    raw = RawItem(url="https://example.test/1", title="One", text="Body", published_at=published)
    source = FakeSource(CONFIG, [raw])
    assert source.fetch_items() == [raw]
    assert source.fetch_calls == 1
    first = source.fetch_items()
    first.clear()
    assert source.fetch_items() == [raw]  # callers get a copy
    extra = RawItem(url="https://example.test/2", title="Two")
    source.add_item(extra)
    assert raw in source.fetch_items()
    assert extra in source.fetch_items()
    assert source.config == CONFIG


def test_fake_ai_provider_returns_draft_with_provenance() -> None:
    provider = FakeAIProvider()
    draft = provider.write_summary(ARTICLE)
    assert "خبر آزمایشی" in draft.title
    assert draft.summary is not None and "خلاصه آزمایشی" in draft.summary
    assert draft.model == "fake-model"
    assert draft.prompt_version == "fake-summary-v1"
    assert draft.tokens_in > 0
    assert draft.tokens_out > 0
    assert provider.calls == [ARTICLE]


def test_fake_ai_provider_headline_only_has_no_summary() -> None:
    provider = FakeAIProvider()
    headline_only = ArticleForWriting(
        title="Headline only",
        body=None,
        body_origin=BodyOrigin.NONE,
        source_name="IRNA",
        language="fa",
        url="https://example.test/2",
    )
    draft = provider.write_summary(headline_only)
    assert draft.summary is None
    assert draft.title.endswith("Headline only")


def test_fake_ai_provider_custom_write_handler() -> None:
    custom = SummaryDraft(
        title="عنوان سفارشی",
        summary="خلاصه سفارشی",
        model="custom-model",
        prompt_version="writing-v1",
        tokens_in=11,
        tokens_out=7,
    )
    provider = FakeAIProvider(write_handler=lambda article: custom)
    assert provider.write_summary(ARTICLE) == custom
    assert provider.calls == [ARTICLE]


def test_fake_ai_provider_fails_then_succeeds() -> None:
    provider = FakeAIProvider(fail_times=2, error=RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        provider.write_summary(ARTICLE)
    with pytest.raises(RuntimeError, match="boom"):
        provider.write_summary(ARTICLE)
    draft = provider.write_summary(ARTICLE)
    assert draft.model == "fake-model"
    assert len(provider.calls) == 3


def test_fake_ai_provider_scoring_and_embeddings() -> None:
    provider = FakeAIProvider()
    article = ArticleForScoring(
        title="Pakistan story",
        body="Body text",
        language="en",
        url="https://example.test/news/1",
    )
    raw = provider.score_item(article)
    assert '"relevance": 4' in raw
    score = provider.parsed_score(article)
    assert score.relevance == 4
    assert score.importance == 4
    assert score.category == Category.POLITICS
    assert len(provider.score_calls) == 2

    assert provider.embedding_tag == "fake:fake-model"
    assert provider.embedding_dimension == 64
    vectors = provider.embed_texts(["same", "same", "different"])
    assert len(vectors) == 3
    assert len(vectors[0]) == 64
    assert vectors[0] == vectors[1]
    assert provider.embed_calls == [["same", "same", "different"]]


def test_fake_ai_provider_scoring_embedding_errors() -> None:
    provider = FakeAIProvider(score_fail_times=1, score_error=RuntimeError("score down"))
    article = ArticleForScoring(
        title="t",
        body=None,
        language="fa",
        url="https://example.test/1",
    )
    with pytest.raises(RuntimeError, match="score down"):
        provider.score_item(article)
    assert provider.score_item(article)

    failing_embeddings = FakeAIProvider(embed_error=RuntimeError("embed down"))
    with pytest.raises(RuntimeError, match="embed down"):
        failing_embeddings.embed_texts(["x"])

    custom = FakeAIProvider(embed_handler=lambda text: [float(len(text))])
    assert custom.embed_texts(["ab", "c"]) == [[2.0], [1.0]]


def test_fake_publisher_records_messages() -> None:
    publisher = FakePublisher()
    first = publisher.publish(OutgoingMessage(channel="test-channel", text="first"))
    second = publisher.publish(OutgoingMessage(channel="test-channel", text="second"))
    assert (first.message_id, second.message_id) == ("fake-1", "fake-2")
    assert [message.text for message in publisher.sent] == ["first", "second"]
    assert all(message.channel == "test-channel" for message in publisher.sent)


def test_fake_publisher_can_fail() -> None:
    publisher = FakePublisher(fail_times=1, error=RuntimeError("telegram down"))
    with pytest.raises(RuntimeError, match="telegram down"):
        publisher.publish(OutgoingMessage(channel="test-channel", text="x"))
    assert publisher.sent == []
    assert publisher.publish(OutgoingMessage(channel="test-channel", text="y")).message_id == (
        "fake-1"
    )
