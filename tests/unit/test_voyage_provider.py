"""Unit tests for the Voyage embeddings provider using an httpx MockTransport (offline)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.ai.base import AIProviderError
from app.ai.voyage import (
    DEFAULT_BASE_URL,
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_MODEL,
    VoyageEmbeddingProvider,
)


def _provider(handler, **kwargs) -> VoyageEmbeddingProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("sleep", lambda seconds: None)
    return VoyageEmbeddingProvider(client=client, **kwargs)


def _embeddings_response(texts: list[str]) -> httpx.Response:
    data = [
        {"index": index, "embedding": [float(len(text)), float(index)]}
        for index, text in reversed(list(enumerate(texts)))
    ]
    return httpx.Response(200, json={"data": data})


def test_provider_defaults_and_constructor_validation() -> None:
    provider = VoyageEmbeddingProvider(api_key="k")
    try:
        assert DEFAULT_BASE_URL == "https://api.voyageai.com/v1"
        assert DEFAULT_MODEL == "voyage-3.5-lite"
        assert DEFAULT_FALLBACK_MODEL == "voyage-3-lite"
        assert provider.embedding_tag == "voyage:voyage-3.5-lite"
        assert provider.embedding_dimension == 1024
        assert provider.resolved_model is None
    finally:
        provider.close()
    with pytest.raises(ValueError, match="VOYAGE_API_KEY"):
        VoyageEmbeddingProvider(api_key="  ")
    with pytest.raises(ValueError, match="model"):
        VoyageEmbeddingProvider(api_key="k", model=" ")
    with pytest.raises(ValueError, match="base_url|VOYAGE_BASE_URL"):
        VoyageEmbeddingProvider(api_key="k", base_url="ftp://example.test")
    with pytest.raises(ValueError, match="timeout"):
        VoyageEmbeddingProvider(api_key="k", timeout=0)
    with pytest.raises(ValueError, match="max_inputs_per_request"):
        VoyageEmbeddingProvider(api_key="k", max_inputs_per_request=0)
    with pytest.raises(ValueError, match="max_tokens_per_request"):
        VoyageEmbeddingProvider(api_key="k", max_tokens_per_request=0)
    with pytest.raises(ValueError, match="max_retries"):
        VoyageEmbeddingProvider(api_key="k", max_retries=-1)
    with pytest.raises(ValueError, match="retry_backoff_seconds"):
        VoyageEmbeddingProvider(api_key="k", retry_backoff_seconds=-1)


def test_embed_texts_sends_document_batch_reorders_and_logs_dimension(caplog) -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == f"{DEFAULT_BASE_URL}/embeddings"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        requests.append(payload)
        return _embeddings_response(payload["input"])

    provider = _provider(handler)
    try:
        with caplog.at_level("INFO", logger="app.ai.voyage"):
            vectors = provider.embed_texts(["a", "bb", "ccc"])
        assert vectors == [[1.0, 0.0], [2.0, 1.0], [3.0, 2.0]]
        assert requests == [
            {
                "model": "voyage-3.5-lite",
                "input": ["a", "bb", "ccc"],
                "input_type": "document",
            }
        ]
        assert provider.embedding_tag == "voyage:voyage-3.5-lite"
        assert provider.resolved_model == "voyage-3.5-lite"
        assert provider.embedding_dimension == 2
        assert "resolved model=voyage-3.5-lite" in caplog.text
        assert "dimension=2" in caplog.text
        assert provider.embed_texts([]) == []
        assert len(requests) == 1
    finally:
        provider.close()


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(404, json={"detail": "model not found"}),
        httpx.Response(400, json={"detail": "unknown model voyage-3.5-lite"}),
    ],
)
def test_primary_model_failure_falls_back_and_sticks_to_fallback(failure, caplog) -> None:
    models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        models.append(payload["model"])
        if payload["model"] == "voyage-3.5-lite":
            return failure
        return _embeddings_response(payload["input"])

    provider = _provider(handler)
    try:
        with caplog.at_level("INFO", logger="app.ai.voyage"):
            first = provider.embed_texts(["a"])
        assert first == [[1.0, 0.0]]
        assert models == ["voyage-3.5-lite", "voyage-3-lite"]
        assert provider.embedding_tag == "voyage:voyage-3-lite"
        assert provider.resolved_model == "voyage-3-lite"
        assert provider.embedding_dimension == 2
        assert "falling back to voyage-3-lite" in caplog.text
        assert "Voyage embeddings resolved model=voyage-3-lite" in caplog.text

        provider.embed_texts(["bb"])
        assert models == ["voyage-3.5-lite", "voyage-3-lite", "voyage-3-lite"]
    finally:
        provider.close()


def test_other_4xx_does_not_retry_or_fallback() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"detail": "input is invalid"})

    provider = _provider(handler, sleep=sleeps.append)
    try:
        with pytest.raises(AIProviderError, match="HTTP 400") as exc_info:
            provider.embed_texts(["a"])
        assert calls == 1
        assert sleeps == []
        assert "input is invalid" in str(exc_info.value)
    finally:
        provider.close()


def test_5xx_retries_up_to_three_times_then_succeeds() -> None:
    responses = [
        httpx.Response(500, text="boom"),
        httpx.Response(503, text="unavailable"),
        _embeddings_response(["a"]),
    ]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    provider = _provider(handler, sleep=sleeps.append, retry_backoff_seconds=1.0)
    try:
        assert provider.embed_texts(["a"]) == [[1.0, 0.0]]
        assert sleeps == [1.0, 2.0]
        assert responses == []
    finally:
        provider.close()


def test_5xx_exhausts_three_retries_then_raises() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(502, text="bad gateway")

    provider = _provider(handler, sleep=sleeps.append, retry_backoff_seconds=1.0)
    try:
        with pytest.raises(AIProviderError, match="HTTP 502"):
            provider.embed_texts(["a"])
        assert calls == 4
        assert sleeps == [1.0, 2.0, 4.0]
    finally:
        provider.close()


def test_429_honors_retry_after_header_and_retries() -> None:
    responses = [
        httpx.Response(429, headers={"Retry-After": "2"}, text="rate limited"),
        _embeddings_response(["a"]),
    ]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    provider = _provider(handler, sleep=sleeps.append)
    try:
        assert provider.embed_texts(["a"]) == [[1.0, 0.0]]
        assert sleeps == [2.0]
    finally:
        provider.close()


def test_network_error_retries_then_becomes_provider_error() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("offline", request=request)

    provider = _provider(handler, sleep=sleeps.append, max_retries=2)
    try:
        with pytest.raises(AIProviderError, match="Voyage API request failed"):
            provider.embed_texts(["a"])
        assert calls == 3
        assert sleeps == [1.0, 2.0]
    finally:
        provider.close()


def test_batches_respect_input_count_and_token_limits() -> None:
    requests: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload["input"])
        return _embeddings_response(payload["input"])

    provider = _provider(handler, max_inputs_per_request=2)
    try:
        vectors = provider.embed_texts(["a", "bb", "ccc", "dddd", "eeeee"])
        assert [len(batch) for batch in requests] == [2, 2, 1]
        assert vectors == [
            [1.0, 0.0],
            [2.0, 1.0],
            [3.0, 0.0],
            [4.0, 1.0],
            [5.0, 0.0],
        ]
    finally:
        provider.close()

    token_requests: list[list[str]] = []

    def token_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        token_requests.append(payload["input"])
        return _embeddings_response(payload["input"])

    token_provider = _provider(token_handler, max_inputs_per_request=100, max_tokens_per_request=5)
    try:
        # Each 7-char text estimates to 3 tokens; two fit in 5, the third starts a new batch.
        token_provider.embed_texts(["aaaaaaa", "bbbbbbb", "ccccccc"])
        assert [len(batch) for batch in token_requests] == [1, 1, 1]
    finally:
        token_provider.close()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]}),
        httpx.Response(200, json={"data": [{"index": 5, "embedding": [1.0]}]}),
        httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [1.0]},
                    {"index": 0, "embedding": [2.0]},
                ]
            },
        ),
        httpx.Response(200, json={"data": [{"index": 0}]}),
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [True]}]}),
        httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [1.0, 2.0]}, {"index": 1, "embedding": [1]}]},
        ),
    ],
)
def test_embed_texts_rejects_bad_responses(response: httpx.Response) -> None:
    provider = _provider(lambda request: response)
    try:
        with pytest.raises(AIProviderError):
            provider.embed_texts(["a", "b"])
    finally:
        provider.close()


def test_embed_texts_rejects_empty_inputs_and_redacts_key_in_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "bad key test-secret-key"})

    provider = _provider(handler, api_key="test-secret-key")
    try:
        with pytest.raises(ValueError, match="non-empty"):
            provider.embed_texts(["a", " "])
        with pytest.raises(AIProviderError) as exc_info:
            provider.embed_texts(["a"])
        message = str(exc_info.value)
        assert "test-secret-key" not in message
        assert "<redacted>" in message
        assert "HTTP 401" in message
    finally:
        provider.close()
