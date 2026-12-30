"""NVIDIA hosted API provider (OpenAI-compatible chat + embeddings) for scoring and writing."""

from __future__ import annotations

import json
from collections.abc import Sequence

import httpx

from app.ai.base import (
    AIProvider,
    AIProviderError,
    ArticleForScoring,
    ArticleForWriting,
    SummaryDraft,
)
from app.ai.scoring import SCORING_PROMPT_VERSION, load_scoring_prompt
from app.ai.writing import (
    WRITING_PROMPT_VERSION,
    SummaryValidationError,
    load_writing_prompt,
    parse_writing_response,
)
from app.core.statuses import BodyOrigin

DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_SCORING_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
DEFAULT_WRITING_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
DEFAULT_EMBEDDING_MODEL = "nvidia/nemotron-3.5-embed-1b"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_TOKENS = 1024
DEFAULT_EMBED_BATCH_SIZE = 32
_NEMOTRON_LIGHTNING_PREFIX = "nvidia/nemotron-3.5-lightning"


def _extract_content(data: dict[str, object]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIProviderError("NVIDIA API response has no choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise AIProviderError("NVIDIA API response has an unexpected choice")
    message = first.get("message")
    if not isinstance(message, dict):
        raise AIProviderError("NVIDIA API response has no message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise AIProviderError("NVIDIA API response has no text content")
    return content


def _extract_usage(data: dict[str, object]) -> tuple[int, int]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        raise AIProviderError("NVIDIA API response has no token usage")
    tokens: list[int] = []
    for key in ("prompt_tokens", "completion_tokens"):
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AIProviderError(f"NVIDIA API response has invalid usage.{key}")
        tokens.append(value)
    return tokens[0], tokens[1]


class NvidiaProvider(AIProvider):
    """Scoring, writing and embeddings via NVIDIA's OpenAI-compatible endpoints.

    `score_item` returns raw JSON text from the chat model; the pipeline validates it.
    `write_summary` validates the writing JSON and returns token usage/provenance.
    The models are configured by name externally so they can be swapped without
    touching pipeline code.
    """

    def __init__(
        self,
        *,
        api_key: str,
        scoring_model: str = DEFAULT_SCORING_MODEL,
        writing_model: str = DEFAULT_WRITING_MODEL,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
        scoring_prompt: str | None = None,
        writing_prompt: str | None = None,
        scoring_prompt_version: str | None = None,
        writing_prompt_version: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("NVIDIA_API_KEY is required")
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        if max_tokens <= 0:
            raise ValueError("max_tokens must be > 0")
        if embed_batch_size <= 0:
            raise ValueError("embed_batch_size must be > 0")
        if not scoring_model.strip() or not writing_model.strip() or not embedding_model.strip():
            raise ValueError("model names must not be empty")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an http(s) URL")
        scoring_prompt_text = (
            scoring_prompt if scoring_prompt is not None else load_scoring_prompt()
        )
        writing_prompt_text = (
            writing_prompt if writing_prompt is not None else load_writing_prompt()
        )
        if not scoring_prompt_text.strip():
            raise ValueError("scoring prompt must not be empty")
        if not writing_prompt_text.strip():
            raise ValueError("writing prompt must not be empty")
        self._api_key = api_key.strip()
        self._scoring_model = scoring_model.strip()
        self._writing_model = writing_model.strip()
        self._embedding_model = embedding_model.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_tokens = max_tokens
        self._embed_batch_size = embed_batch_size
        self._scoring_prompt = scoring_prompt_text
        self._writing_prompt = writing_prompt_text
        self._scoring_prompt_version = scoring_prompt_version or SCORING_PROMPT_VERSION
        self._writing_prompt_version = writing_prompt_version or WRITING_PROMPT_VERSION
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    @property
    def embedding_tag(self) -> str:
        return f"nvidia:{self._embedding_model}"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> NvidiaProvider:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _post_json(self, path: str, payload: dict[str, object]) -> dict[str, object]:
        try:
            response = self._client.post(
                f"{self._base_url}{path}",
                headers=self._headers(),
                json=payload,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise AIProviderError(f"NVIDIA API request failed: {exc}") from exc
        if response.status_code != 200:
            raise AIProviderError(f"NVIDIA API returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderError("NVIDIA API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise AIProviderError("NVIDIA API returned an unexpected response")
        return data

    def score_item(self, article: ArticleForScoring) -> str:
        article_data = {
            "title": article.title,
            "body": article.body or "",
            "language": article.language,
            "url": article.url,
        }
        payload: dict[str, object] = {
            "model": article.model or self._scoring_model,
            "messages": [
                {"role": "system", "content": article.prompt or self._scoring_prompt},
                {
                    "role": "user",
                    "content": "Article data (JSON):\n"
                    + json.dumps(article_data, ensure_ascii=False),
                },
            ],
            "temperature": 0,
            "max_tokens": self._max_tokens,
        }
        data = self._post_json("/chat/completions", payload)
        return _extract_content(data)

    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        headline_only = article.body_origin == BodyOrigin.NONE or not (
            article.body and article.body.strip()
        )
        article_data = {
            "title": article.title,
            "body": article.body or "",
            "body_origin": article.body_origin.value,
            "source_name": article.source_name,
            "language": article.language,
            "url": article.url,
        }
        writing_model = article.model or self._writing_model
        payload: dict[str, object] = {
            "model": writing_model,
            "messages": [
                {"role": "system", "content": article.prompt or self._writing_prompt},
                {
                    "role": "user",
                    "content": "Article data (JSON):\n"
                    + json.dumps(article_data, ensure_ascii=False),
                },
            ],
            "temperature": 0,
            "max_tokens": self._max_tokens,
        }
        if writing_model.lower().startswith(_NEMOTRON_LIGHTNING_PREFIX):
            # Lightning is a reasoning model; structured writing must not spend the
            # budget on hidden reasoning tokens (which can also time out the request).
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        data = self._post_json("/chat/completions", payload)
        content = _extract_content(data)
        tokens_in, tokens_out = _extract_usage(data)
        try:
            written = parse_writing_response(content)
        except SummaryValidationError as exc:
            raise AIProviderError(f"NVIDIA writing response is invalid: {exc}") from exc
        if headline_only:
            summary = None
        else:
            if written.summary is None:
                raise AIProviderError("NVIDIA writing response is missing a summary")
            summary = written.summary
        return SummaryDraft(
            title=written.title,
            summary=summary,
            model=writing_model,
            prompt_version=article.prompt_version or self._writing_prompt_version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("embedding inputs must be non-empty strings")
        embeddings: list[list[float]] = []
        for start in range(0, len(texts), self._embed_batch_size):
            batch = list(texts[start : start + self._embed_batch_size])
            payload: dict[str, object] = {
                "model": self._embedding_model,
                "input": batch,
                "input_type": "passage",
                "encoding_format": "float",
                "truncate": "END",
            }
            data = self._post_json("/embeddings", payload)
            entries = data.get("data")
            if not isinstance(entries, list) or len(entries) != len(batch):
                raise AIProviderError("NVIDIA embeddings response has the wrong count")
            ordered: list[object] = [None] * len(batch)
            for entry in entries:
                if not isinstance(entry, dict):
                    raise AIProviderError("NVIDIA embeddings response has an invalid entry")
                index = entry.get("index")
                if (
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or index < 0
                    or index >= len(batch)
                    or ordered[index] is not None
                ):
                    raise AIProviderError("NVIDIA embeddings response has invalid indexes")
                ordered[index] = entry.get("embedding")
            for vector in ordered:
                if not isinstance(vector, list) or not vector:
                    raise AIProviderError("NVIDIA embeddings response is missing a vector")
                values: list[float] = []
                for value in vector:
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise AIProviderError("NVIDIA embedding vector has a non-number")
                    values.append(float(value))
                embeddings.append(values)
        return embeddings
