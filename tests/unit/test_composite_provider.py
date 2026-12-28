"""Unit tests for the composite AI provider routing embeddings separately from chat."""

from __future__ import annotations

from app.ai.base import AIProviderError, ArticleForScoring, ArticleForWriting
from app.ai.composite import CompositeAIProvider
from app.ai.fake import FakeAIProvider
from app.core.statuses import BodyOrigin


def test_composite_routes_chat_and_embeddings_independently() -> None:
    chat = FakeAIProvider(model="chat-model", embedding_tag="chat:embed")
    chat.embed_error = AIProviderError("chat embeddings must not be called")
    embedder = FakeAIProvider(
        model="embed-model",
        embedding_tag="voyage:test-model",
        embedding_dimension=3,
        embed_handler=lambda text: [float(len(text)), 0.0, 1.0],
    )
    provider = CompositeAIProvider(chat=chat, embedder=embedder)

    article = ArticleForScoring(
        title="Pakistan story",
        body="Body",
        language="en",
        url="https://example.test/1",
    )
    raw = provider.score_item(article)
    assert '"relevance": 4' in raw
    assert chat.score_calls == [article]

    writing = ArticleForWriting(
        title="Story",
        body="Body",
        body_origin=BodyOrigin.FEED,
        source_name="Dawn",
        language="en",
        url="https://example.test/1",
    )
    draft = provider.write_summary(writing)
    assert draft.model == "chat-model"
    assert chat.calls == [writing]

    assert provider.embedding_tag == "voyage:test-model"
    assert provider.embedding_dimension == 3
    assert provider.embed_texts(["abc"]) == [[3.0, 0.0, 1.0]]
    assert chat.embed_calls == []
    assert embedder.embed_calls == [["abc"]]
    assert chat.score_calls == [article]
    assert embedder.calls == []
    assert embedder.score_calls == []
