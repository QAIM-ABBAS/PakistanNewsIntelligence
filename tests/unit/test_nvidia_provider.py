"""Unit tests for the NVIDIA hosted provider using an httpx MockTransport (offline)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.ai.base import AIProviderError, ArticleForScoring, ArticleForWriting
from app.ai.nvidia import (
    DEFAULT_BASE_URL,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_SCORING_MODEL,
    DEFAULT_WRITING_MODEL,
    NvidiaProvider,
)
from app.ai.scoring import SCORING_PROMPT_VERSION, load_scoring_prompt
from app.ai.writing import WRITING_PROMPT_VERSION, load_writing_prompt
from app.core.statuses import BodyOrigin

ARTICLE = ArticleForScoring(
    title="Pakistan and Iran sign trade agreement",
    body="The ministers met in Islamabad.",
    language="en",
    url="https://example.test/news/1",
)

WRITING_ARTICLE = ArticleForWriting(
    title="Pakistan and Iran sign trade agreement",
    body="The ministers met in Islamabad and signed the agreement.",
    body_origin=BodyOrigin.PAGE,
    source_name="Dawn",
    language="en",
    url="https://example.test/news/1",
)


def _provider(handler, **kwargs) -> NvidiaProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return NvidiaProvider(api_key="test-key", client=client, **kwargs)


def test_provider_defaults_and_constructor_validation() -> None:
    provider = NvidiaProvider(api_key="k")
    try:
        assert DEFAULT_BASE_URL == "https://integrate.api.nvidia.com/v1"
        assert DEFAULT_SCORING_MODEL == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert DEFAULT_WRITING_MODEL == "nvidia/nemotron-3.5-lightning-30b-a3b"
        assert DEFAULT_EMBEDDING_MODEL == "nvidia/nemotron-3.5-embed-1b"
        assert provider.embedding_tag == "nvidia:nvidia/nemotron-3.5-embed-1b"
        assert SCORING_PROMPT_VERSION == "scoring-v1"
        assert WRITING_PROMPT_VERSION == "writing-v1"
    finally:
        provider.close()
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        NvidiaProvider(api_key="  ")
    with pytest.raises(ValueError, match="timeout"):
        NvidiaProvider(api_key="k", timeout=0)
    with pytest.raises(ValueError, match="max_tokens"):
        NvidiaProvider(api_key="k", max_tokens=0)
    with pytest.raises(ValueError, match="base_url"):
        NvidiaProvider(api_key="k", base_url="ftp://example.test")
    with pytest.raises(ValueError, match="model"):
        NvidiaProvider(api_key="k", scoring_model=" ")
    with pytest.raises(ValueError, match="model"):
        NvidiaProvider(api_key="k", writing_model=" ")
    with pytest.raises(ValueError, match="embed_batch_size"):
        NvidiaProvider(api_key="k", embed_batch_size=0)


def test_score_item_posts_versioned_prompt_and_returns_content() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "POST"
        assert str(request.url) == f"{DEFAULT_BASE_URL}/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["model"] == "custom/model"
        assert payload["temperature"] == 0
        assert payload["max_tokens"] == 512
        assert payload["messages"][0] == {
            "role": "system",
            "content": load_scoring_prompt(),
        }
        user_content = payload["messages"][1]["content"]
        assert user_content.startswith("Article data (JSON):\n")
        data = json.loads(user_content.split("\n", 1)[1])
        assert data == {
            "title": ARTICLE.title,
            "body": ARTICLE.body,
            "language": "en",
            "url": ARTICLE.url,
        }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"relevance": 4, "importance": 5, "category": "economy"}'
                        }
                    }
                ]
            },
        )

    provider = _provider(handler, scoring_model="custom/model", max_tokens=512)
    try:
        raw = provider.score_item(ARTICLE)
    finally:
        provider.close()
    assert raw == '{"relevance": 4, "importance": 5, "category": "economy"}'
    assert len(seen) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]}),
    ],
)
def test_score_item_provider_errors(response: httpx.Response) -> None:
    provider = _provider(lambda request: response)
    try:
        with pytest.raises(AIProviderError):
            provider.score_item(ARTICLE)
    finally:
        provider.close()


def test_score_item_network_error_becomes_provider_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = _provider(handler)
    try:
        with pytest.raises(AIProviderError, match="request failed"):
            provider.score_item(ARTICLE)
    finally:
        provider.close()


def _chat_response(content: str, *, usage: object | None = None) -> httpx.Response:
    payload: dict[str, object] = {
        "choices": [{"message": {"content": content}}],
    }
    if usage is not None:
        payload["usage"] = usage
    return httpx.Response(200, json=payload)


def test_write_summary_posts_prompt_and_returns_usage_provenance() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{DEFAULT_BASE_URL}/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["model"] == "custom/writer"
        assert payload["temperature"] == 0
        assert payload["max_tokens"] == 512
        assert "chat_template_kwargs" not in payload
        assert payload["messages"][0] == {
            "role": "system",
            "content": load_writing_prompt(),
        }
        user_content = payload["messages"][1]["content"]
        assert user_content.startswith("Article data (JSON):\n")
        data = json.loads(user_content.split("\n", 1)[1])
        assert data == {
            "title": WRITING_ARTICLE.title,
            "body": WRITING_ARTICLE.body,
            "body_origin": "page",
            "source_name": "Dawn",
            "language": "en",
            "url": WRITING_ARTICLE.url,
        }
        return _chat_response(
            '{"title": "پاکستان و ایران توافق تجاری امضا کردند", '
            '"summary": "وزیران دو کشور توافق را امضا کردند."}',
            usage={"prompt_tokens": 120, "completion_tokens": 45},
        )

    provider = _provider(handler, writing_model="custom/writer", max_tokens=512)
    try:
        draft = provider.write_summary(WRITING_ARTICLE)
    finally:
        provider.close()
    assert draft.title == "پاکستان و ایران توافق تجاری امضا کردند"
    assert draft.summary == "وزیران دو کشور توافق را امضا کردند."
    assert draft.model == "custom/writer"
    assert draft.prompt_version == "writing-v1"
    assert (draft.tokens_in, draft.tokens_out) == (120, 45)


def test_write_summary_disables_thinking_for_nemotron_lightning() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == DEFAULT_WRITING_MODEL
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        return _chat_response(
            '{"title": "تیتر", "summary": "خلاصه"}',
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )

    provider = _provider(handler)
    try:
        draft = provider.write_summary(WRITING_ARTICLE)
    finally:
        provider.close()
    assert draft.title == "تیتر"
    assert draft.summary == "خلاصه"


def test_write_summary_headline_only_never_returns_a_summary() -> None:
    article = ArticleForWriting(
        title="Headline only",
        body=None,
        body_origin=BodyOrigin.NONE,
        source_name="IRNA",
        language="en",
        url="https://example.test/news/2",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        data = json.loads(payload["messages"][1]["content"].split("\n", 1)[1])
        assert data["body"] == ""
        assert data["body_origin"] == "none"
        return _chat_response(
            '{"title": "فقط تیتر", "summary": "مدل یک خلاصه ساخت"}',
            usage={"prompt_tokens": 50, "completion_tokens": 10},
        )

    provider = _provider(handler)
    try:
        draft = provider.write_summary(article)
    finally:
        provider.close()
    assert draft.title == "فقط تیتر"
    assert draft.summary is None
    assert (draft.tokens_in, draft.tokens_out) == (50, 10)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        _chat_response("not json", usage={"prompt_tokens": 1, "completion_tokens": 1}),
        _chat_response(
            '{"title": "تیتر", "summary": null}',
            usage={"prompt_tokens": 1, "completion_tokens": 1},
        ),
        _chat_response(
            '{"title": "تیتر", "summary": "خلاصه"}',
        ),
        _chat_response(
            '{"title": "تیتر", "summary": "خلاصه"}',
            usage={"prompt_tokens": "1", "completion_tokens": 1},
        ),
        _chat_response(
            '{"title": "تیتر", "summary": "خلاصه"}',
            usage={"prompt_tokens": 1, "completion_tokens": -1},
        ),
        _chat_response(
            '{"title": "تیتر", "summary": "خلاصه"}',
            usage={"prompt_tokens": 1},
        ),
    ],
)
def test_write_summary_provider_errors(response: httpx.Response) -> None:
    provider = _provider(lambda request: response)
    try:
        with pytest.raises(AIProviderError):
            provider.write_summary(WRITING_ARTICLE)
    finally:
        provider.close()


def test_write_summary_network_error_becomes_provider_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = _provider(handler)
    try:
        with pytest.raises(AIProviderError, match="request failed"):
            provider.write_summary(WRITING_ARTICLE)
    finally:
        provider.close()


def test_embed_texts_batches_and_orders_by_index() -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{DEFAULT_BASE_URL}/embeddings"
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["model"] == "embed/model"
        assert payload["input_type"] == "passage"
        assert payload["encoding_format"] == "float"
        assert payload["truncate"] == "END"
        batch = payload["input"]
        # Return entries out of order to prove index-based ordering.
        data = [
            {"index": index, "embedding": [float(len(text)), float(index)]}
            for index, text in reversed(list(enumerate(batch)))
        ]
        return httpx.Response(200, json={"data": data})

    provider = _provider(handler, embedding_model="embed/model", embed_batch_size=2)
    try:
        vectors = provider.embed_texts(["a", "bb", "ccc"])
    finally:
        provider.close()
    assert vectors == [[1.0, 0.0], [2.0, 1.0], [3.0, 0.0]]
    assert [request["input"] for request in requests] == [["a", "bb"], ["ccc"]]
    assert provider.embed_texts([]) == []


def test_embed_texts_rejects_bad_inputs_and_responses() -> None:
    def bad_count(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    provider = _provider(bad_count)
    try:
        with pytest.raises(AIProviderError, match="wrong count"):
            provider.embed_texts(["a", "b"])
        with pytest.raises(ValueError, match="non-empty"):
            provider.embed_texts(["a", " "])
    finally:
        provider.close()

    def bad_index(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 5, "embedding": [1.0]}]},
        )

    provider = _provider(bad_index)
    try:
        with pytest.raises(AIProviderError, match="invalid indexes"):
            provider.embed_texts(["a"])
    finally:
        provider.close()

    def duplicate_index(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [1.0]},
                    {"index": 0, "embedding": [2.0]},
                ]
            },
        )

    provider = _provider(duplicate_index)
    try:
        with pytest.raises(AIProviderError, match="invalid indexes"):
            provider.embed_texts(["a", "b"])
    finally:
        provider.close()

    def missing_vector(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0}]})

    provider = _provider(missing_vector)
    try:
        with pytest.raises(AIProviderError, match="missing a vector"):
            provider.embed_texts(["a"])
    finally:
        provider.close()

    def bad_value(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [True]}]})

    provider = _provider(bad_value)
    try:
        with pytest.raises(AIProviderError, match="non-number"):
            provider.embed_texts(["a"])
    finally:
        provider.close()
