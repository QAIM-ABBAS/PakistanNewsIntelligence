"""Jina AI embeddings provider used by dedupe (OpenAI-compatible embeddings endpoint)."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence

import httpx

from app.ai.base import AIProviderError, EmbeddingProvider

DEFAULT_BASE_URL = "https://api.jina.ai/v1"
DEFAULT_MODEL = "jina-embeddings-v5.1-omni-small"
# Symmetric semantic similarity is what dedupe needs (duplicate article detection).
DEFAULT_TASK = "text-matching"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_INPUTS_PER_REQUEST = 1000
# Conservative per-request token budget; the model context allows more per input.
DEFAULT_MAX_TOKENS_PER_REQUEST = 100_000
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
MAX_ERROR_BODY_CHARS = 300
KNOWN_MODEL_DIMENSIONS: dict[str, int] = {
    "jina-embeddings-v5.1-omni-small": 1024,
}

logger = logging.getLogger(__name__)


def _estimate_tokens(text: str) -> int:
    # Deliberately conservative (Persian/English mixed text can be denser than 4 chars/token).
    return max(1, len(text) // 3 + 1)


class JinaEmbeddingProvider(EmbeddingProvider):
    """Document embeddings via Jina AI with batching and retries."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        task: str = DEFAULT_TASK,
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
            raise ValueError("JINA_API_KEY is required for Jina embeddings; set it in .env")
        cleaned_model = model.strip()
        cleaned_task = task.strip()
        if not cleaned_model:
            raise ValueError("Jina model name must not be empty")
        if not cleaned_task:
            raise ValueError("Jina task must not be empty")
        if not base_url.strip().startswith(("http://", "https://")):
            raise ValueError("JINA_BASE_URL must start with http:// or https://")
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
        self._model = cleaned_model
        self._task = cleaned_task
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
        return f"jina:{self._model}"

    @property
    def embedding_dimension(self) -> int | None:
        if self._dimension is not None:
            return self._dimension
        return KNOWN_MODEL_DIMENSIONS.get(self._model)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> JinaEmbeddingProvider:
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

    def _request_with_retries(self, batch: list[str]) -> httpx.Response:
        payload: dict[str, object] = {
            "model": self._model,
            "input": batch,
            "task": self._task,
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
                        f"Jina API request failed: {self._redact(str(exc))}"
                    ) from exc
                delay = self._retry_delay(attempt, None)
                logger.warning(
                    "Jina embeddings network error; retrying in %.2fs (%d/%d): %s",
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
                        f"Jina API returned HTTP {status}: {self._safe_body(response)}"
                    )
                delay = self._retry_delay(attempt, response)
                logger.warning(
                    "Jina embeddings HTTP %d; retrying in %.2fs (%d/%d)",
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
            raise AIProviderError("Jina API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise AIProviderError("Jina API returned an unexpected response")
        entries = data.get("data")
        if not isinstance(entries, list) or len(entries) != expected_count:
            raise AIProviderError("Jina embeddings response has the wrong count")
        ordered: list[object] = [None] * expected_count
        for entry in entries:
            if not isinstance(entry, dict):
                raise AIProviderError("Jina embeddings response has an invalid entry")
            index = entry.get("index")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= expected_count
                or ordered[index] is not None
            ):
                raise AIProviderError("Jina embeddings response has invalid indexes")
            ordered[index] = entry.get("embedding")
        embeddings: list[list[float]] = []
        dimension: int | None = None
        for vector in ordered:
            if not isinstance(vector, list) or not vector:
                raise AIProviderError("Jina embeddings response is missing a vector")
            values: list[float] = []
            for value in vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise AIProviderError("Jina embedding vector has a non-number")
                number = float(value)
                if not math.isfinite(number):
                    raise AIProviderError("Jina embedding vector has a non-finite number")
                values.append(number)
            if dimension is None:
                dimension = len(values)
            elif len(values) != dimension:
                raise AIProviderError("Jina embedding vectors have different dimensions")
            embeddings.append(values)
        return embeddings

    def _mark_dimension(self, embeddings: list[list[float]]) -> None:
        if self._dimension is None:
            self._dimension = len(embeddings[0])
            logger.info(
                "Jina embedding vector dimension=%d model=%s tag=%s",
                self._dimension,
                self._model,
                self.embedding_tag,
            )

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        response = self._request_with_retries(batch)
        if response.status_code == 200:
            embeddings = self._parse_response(response, len(batch))
            self._mark_dimension(embeddings)
            return embeddings
        raise AIProviderError(
            f"Jina API returned HTTP {response.status_code}: {self._safe_body(response)}"
        )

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
