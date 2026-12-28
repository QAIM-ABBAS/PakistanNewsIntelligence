"""Voyage AI embeddings provider used by dedupe (OpenAI-compatible embeddings endpoint)."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence

import httpx

from app.ai.base import AIProviderError, EmbeddingProvider

DEFAULT_BASE_URL = "https://api.voyageai.com/v1"
DEFAULT_MODEL = "voyage-4-lite"
DEFAULT_FALLBACK_MODEL = "voyage-3-lite"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_INPUTS_PER_REQUEST = 1000
# Conservative for both models: voyage-4-lite allows 1M tokens/request and
# voyage-3-lite allows 120K; 100K stays below both limits when falling back.
DEFAULT_MAX_TOKENS_PER_REQUEST = 100_000
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
MAX_ERROR_BODY_CHARS = 300
KNOWN_MODEL_DIMENSIONS: dict[str, int] = {
    "voyage-4-lite": 1024,
    "voyage-3.5-lite": 1024,
    "voyage-3-lite": 512,
    "voyage-3.5": 1024,
    "voyage-3": 1024,
}

logger = logging.getLogger(__name__)


def _estimate_tokens(text: str) -> int:
    # Deliberately conservative (Persian/English mixed text can be denser than 4 chars/token).
    return max(1, len(text) // 3 + 1)


def _looks_like_unknown_model(status: int, body: str) -> bool:
    if status == 404:
        return True
    if status != 400:
        return False
    lowered = body.lower()
    return "model" in lowered and any(
        marker in lowered
        for marker in (
            "not found",
            "unknown",
            "invalid",
            "does not exist",
            "not exist",
            "no such",
            "not available",
            "unsupported",
            "not supported",
        )
    )


class VoyageEmbeddingProvider(EmbeddingProvider):
    """Document embeddings via Voyage AI with model fallback, batching and retries."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        fallback_model: str | None = DEFAULT_FALLBACK_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_inputs_per_request: int = DEFAULT_MAX_INPUTS_PER_REQUEST,
        max_tokens_per_request: int = DEFAULT_MAX_TOKENS_PER_REQUEST,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("VOYAGE_API_KEY is required for Voyage embeddings; set it in .env")
        cleaned_model = model.strip()
        cleaned_fallback = fallback_model.strip() if fallback_model else None
        if not cleaned_model:
            raise ValueError("Voyage model name must not be empty")
        if not base_url.strip().startswith(("http://", "https://")):
            raise ValueError("VOYAGE_BASE_URL must start with http:// or https://")
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        if max_inputs_per_request <= 0:
            raise ValueError("max_inputs_per_request must be > 0")
        if max_tokens_per_request <= 0:
            raise ValueError("max_tokens_per_request must be > 0")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0")
        self._api_key = api_key.strip()
        self._configured_model = cleaned_model
        self._model = cleaned_model
        self._fallback_model = (
            cleaned_fallback if cleaned_fallback and cleaned_fallback != cleaned_model else None
        )
        self._model_resolved = False
        self._model_logged = False
        self._dimension: int | None = None
        self._base_url = base_url.strip().rstrip("/")
        self._timeout = timeout
        self._max_inputs_per_request = max_inputs_per_request
        self._max_tokens_per_request = max_tokens_per_request
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._sleep = sleep
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    @property
    def embedding_tag(self) -> str:
        return f"voyage:{self._model}"

    @property
    def embedding_dimension(self) -> int | None:
        if self._dimension is not None:
            return self._dimension
        return KNOWN_MODEL_DIMENSIONS.get(self._model)

    @property
    def resolved_model(self) -> str | None:
        return self._model if self._model_resolved else None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> VoyageEmbeddingProvider:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _redact(self, text: str) -> str:
        return text.replace(self._api_key, "<redacted>")

    def _safe_body(self, response: httpx.Response) -> str:
        text = self._redact(response.text).strip().replace("\n", " ")
        if len(text) > MAX_ERROR_BODY_CHARS:
            return text[: MAX_ERROR_BODY_CHARS - 3] + "..."
        return text

    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None and response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    seconds = float(retry_after)
                except ValueError:
                    seconds = -1.0
                if 0 <= seconds <= 60:
                    return seconds
        return self._retry_backoff_seconds * (2**attempt)

    def _request_with_retries(self, model: str, batch: list[str]) -> httpx.Response:
        payload: dict[str, object] = {
            "model": model,
            "input": batch,
            "input_type": "document",
        }
        url = f"{self._base_url}/embeddings"
        attempt = 0
        while True:
            try:
                response = self._client.post(
                    url,
                    headers=self._headers(),
                    json=payload,
                    timeout=self._timeout,
                )
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise AIProviderError(
                        f"Voyage API request failed: {self._redact(str(exc))}"
                    ) from exc
                delay = self._retry_delay(attempt, None)
                logger.warning(
                    "Voyage embeddings network error; retrying in %.2fs (%d/%d): %s",
                    delay,
                    attempt + 1,
                    self._max_retries,
                    self._redact(str(exc)),
                )
                self._sleep(delay)
                attempt += 1
                continue

            status = response.status_code
            if status == 200:
                return response
            if status == 429 or 500 <= status < 600:
                if attempt >= self._max_retries:
                    raise AIProviderError(
                        f"Voyage API returned HTTP {status}: {self._safe_body(response)}"
                    )
                delay = self._retry_delay(attempt, response)
                logger.warning(
                    "Voyage embeddings HTTP %d; retrying in %.2fs (%d/%d)",
                    status,
                    delay,
                    attempt + 1,
                    self._max_retries,
                )
                self._sleep(delay)
                attempt += 1
                continue
            return response

    def _parse_response(self, response: httpx.Response, expected_count: int) -> list[list[float]]:
        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderError("Voyage API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise AIProviderError("Voyage API returned an unexpected response")
        entries = data.get("data")
        if not isinstance(entries, list) or len(entries) != expected_count:
            raise AIProviderError("Voyage embeddings response has the wrong count")
        ordered: list[object] = [None] * expected_count
        for entry in entries:
            if not isinstance(entry, dict):
                raise AIProviderError("Voyage embeddings response has an invalid entry")
            index = entry.get("index")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= expected_count
                or ordered[index] is not None
            ):
                raise AIProviderError("Voyage embeddings response has invalid indexes")
            ordered[index] = entry.get("embedding")
        embeddings: list[list[float]] = []
        dimension: int | None = None
        for vector in ordered:
            if not isinstance(vector, list) or not vector:
                raise AIProviderError("Voyage embeddings response is missing a vector")
            values: list[float] = []
            for value in vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise AIProviderError("Voyage embedding vector has a non-number")
                number = float(value)
                if not math.isfinite(number):
                    raise AIProviderError("Voyage embedding vector has a non-finite number")
                values.append(number)
            if dimension is None:
                dimension = len(values)
            elif len(values) != dimension:
                raise AIProviderError("Voyage embedding vectors have different dimensions")
            embeddings.append(values)
        return embeddings

    def _mark_resolved(self, model: str, embeddings: list[list[float]]) -> None:
        self._model = model
        self._model_resolved = True
        if not self._model_logged:
            logger.info(
                "Voyage embeddings resolved model=%s requested=%s",
                model,
                self._configured_model,
            )
            self._model_logged = True
        if self._dimension is None:
            self._dimension = len(embeddings[0])
            logger.info(
                "Voyage embedding vector dimension=%d model=%s tag=%s",
                self._dimension,
                model,
                self.embedding_tag,
            )

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        candidates = [self._model]
        if (
            not self._model_resolved
            and self._fallback_model is not None
            and self._fallback_model not in candidates
        ):
            candidates.append(self._fallback_model)
        for index, model in enumerate(candidates):
            response = self._request_with_retries(model, batch)
            if response.status_code == 200:
                embeddings = self._parse_response(response, len(batch))
                self._mark_resolved(model, embeddings)
                return embeddings
            body = self._safe_body(response)
            if index < len(candidates) - 1 and _looks_like_unknown_model(
                response.status_code, body
            ):
                logger.warning(
                    "Voyage model %s unavailable (HTTP %d); falling back to %s",
                    model,
                    response.status_code,
                    candidates[index + 1],
                )
                continue
            raise AIProviderError(f"Voyage API returned HTTP {response.status_code}: {body}")
        raise AIProviderError("Voyage API model fallback exhausted")

    def _batches(self, texts: list[str]) -> list[list[str]]:
        batches: list[list[str]] = []
        current: list[str] = []
        tokens = 0
        for text in texts:
            estimate = _estimate_tokens(text)
            if current and (
                len(current) >= self._max_inputs_per_request
                or tokens + estimate > self._max_tokens_per_request
            ):
                batches.append(current)
                current = []
                tokens = 0
            current.append(text)
            tokens += estimate
        if current:
            batches.append(current)
        return batches

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("embedding inputs must be non-empty strings")
        embeddings: list[list[float]] = []
        for batch in self._batches(list(texts)):
            embeddings.extend(self._embed_batch(batch))
        return embeddings
