"""Opt-in Google News adapter: RSS feed plus cached wrapper-link decoding.

Google News RSS item links are opaque wrappers (`news.google.com/rss/articles/...`).
Resolving one takes two requests: a HTML page carrying a signature/timestamp, then
an unofficial batchexecute RPC. That flow can change or be rate-limited, so this
adapter is disabled by default, decodes at a low request rate, caches every attempt
(including failures) and falls back to the wrapper URL/headline when decoding fails.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from app.sources.base import RawItem, SourceAdapter
from app.sources.config import SourceConfig
from app.sources.rss import RSSAdapter, make_http_client
from app.sources.urls import InvalidURL, normalize_url

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 25.0
# 0.5 requests/second: at most 2 requests for each new wrapper, never for cached ones.
DEFAULT_REQUEST_INTERVAL_SECONDS = 2.0
BATCH_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
RPC_ID = "Fbv4je"

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_WRAPPER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class DecodeError(Exception):
    """One wrapper link could not be decoded; the item falls back to its headline."""


@dataclass(frozen=True, slots=True)
class CachedDecode:
    decoded_url: str | None
    error: str | None


class DecodeCache(Protocol):
    def get(self, google_url: str) -> CachedDecode | None: ...

    def put(self, google_url: str, *, decoded_url: str | None, error: str | None) -> None: ...


class MemoryDecodeCache:
    """In-memory fallback cache (the fetcher uses the database-backed cache)."""

    def __init__(self) -> None:
        self._records: dict[str, CachedDecode] = {}

    def get(self, google_url: str) -> CachedDecode | None:
        return self._records.get(google_url)

    def put(self, google_url: str, *, decoded_url: str | None, error: str | None) -> None:
        self._records.setdefault(google_url, CachedDecode(decoded_url=decoded_url, error=error))


@dataclass(frozen=True, slots=True)
class _Locale:
    hl: str
    gl: str
    ceid: str
    rpc_locale: str


def _locale_from_url(url: str) -> _Locale:
    query = parse_qs(urlsplit(url).query)
    hl = (query.get("hl") or ["en-US"])[0]
    gl = (query.get("gl") or ["US"])[0].upper()
    ceid = (query.get("ceid") or [f"{gl}:{hl.split('-')[0]}"])[0]
    if ":" in ceid:
        country, language = ceid.split(":", 1)
    else:
        country, language = gl, hl.split("-")[0]
    return _Locale(hl=hl, gl=gl, ceid=ceid, rpc_locale=f"{country}:{language}")


def _is_google_news_host(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    return host == "news.google.com" or host.startswith("news.google.")


def _wrapper_parts(url: str) -> tuple[str, str] | None:
    """Return (host, article_id) for a Google News wrapper URL, else None."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if not _is_google_news_host(parts.hostname):
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) >= 3 and segments[-3] == "rss" and segments[-2] == "articles":
        return parts.hostname.lower(), segments[-1]
    if len(segments) >= 2 and segments[-2] == "articles":
        return parts.hostname.lower(), segments[-1]
    return None


def is_google_news_wrapper(url: str) -> bool:
    return _wrapper_parts(url) is not None


def _cache_key(url: str) -> str:
    try:
        return normalize_url(url)
    except InvalidURL:
        return url.strip()


class _WrapperPageParser(HTMLParser):
    """Find the `c-wiz > div[jscontroller]` signature/timestamp attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[str] = []
        self.signature: str | None = None
        self.timestamp: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        attributes = {name.lower(): (value or "") for name, value in attrs}
        parent = self._stack[-1] if self._stack else None
        if (
            self.signature is None
            and lowered == "div"
            and parent == "c-wiz"
            and "jscontroller" in attributes
            and attributes.get("data-n-a-sg")
            and attributes.get("data-n-a-ts")
        ):
            self.signature = attributes["data-n-a-sg"]
            self.timestamp = attributes["data-n-a-ts"]
        if lowered not in _VOID_TAGS:
            self._stack.append(lowered)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Self-closing tags (e.g. <br/>) must not stay on the ancestor stack.
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID_TAGS and self._stack and self._stack[-1] == tag.lower():
            self._stack.pop()

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index] == lowered:
                del self._stack[index:]
                return


def _parse_wrapper_page(html_text: str) -> tuple[str, str]:
    parser = _WrapperPageParser()
    try:
        parser.feed(html_text)
    except Exception as exc:  # malformed HTML should just fail this item
        raise DecodeError(f"wrapper page could not be parsed: {exc}") from exc
    if not parser.signature or not parser.timestamp:
        raise DecodeError("wrapper page is missing signature/timestamp")
    return parser.signature, parser.timestamp


def _build_batch_body(article_id: str, timestamp: str, signature: str, locale: _Locale) -> str:
    payload = [
        "garturlreq",
        [
            [
                "X",
                "X",
                ["X", "X"],
                None,
                None,
                1,
                1,
                locale.rpc_locale,
                None,
                1,
                None,
                None,
                None,
                None,
                None,
                0,
                1,
            ],
            "X",
            "X",
            1,
            [1, 1, 1],
            1,
            1,
            None,
            0,
            0,
            None,
            0,
        ],
        article_id,
        timestamp,
        signature,
    ]
    envelope = [[[RPC_ID, json.dumps(payload, separators=(",", ":"))]]]
    return "f.req=" + quote(json.dumps(envelope, separators=(",", ":")))


def _validate_decoded_url(url: object) -> str:
    if not isinstance(url, str) or not url.strip():
        raise DecodeError("decoded URL is empty")
    candidate = url.strip()
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise DecodeError(f"decoded URL is invalid: {exc}") from exc
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise DecodeError("decoded URL is not an absolute http(s) URL")
    if _is_google_news_host(parts.hostname or ""):
        raise DecodeError("decoded URL is still a Google News URL")
    return candidate


def _parse_batch_response(text: str) -> str:
    """Extract the publisher URL from a batchexecute response."""
    body = text.split("\n\n", 1)[1] if "\n\n" in text else text
    try:
        rows = json.loads(body)
    except json.JSONDecodeError as exc:
        raise DecodeError(f"batchexecute response is not JSON: {exc}") from exc
    if not isinstance(rows, list):
        raise DecodeError("batchexecute response has an unexpected shape")
    for row in rows:
        if isinstance(row, list) and len(row) >= 3 and row[1] == RPC_ID and isinstance(row[2], str):
            try:
                inner = json.loads(row[2])
            except json.JSONDecodeError:
                continue
            if isinstance(inner, list) and len(inner) >= 2:
                return _validate_decoded_url(inner[1])
    raise DecodeError("batchexecute response did not contain a publisher URL")


class GoogleNewsAdapter(SourceAdapter):
    """Fetch a Google News RSS feed and resolve its wrapper links (cached, slow)."""

    def __init__(
        self,
        config: SourceConfig,
        *,
        client: httpx.Client | None = None,
        cache: DecodeCache | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        request_interval_seconds: float = DEFAULT_REQUEST_INTERVAL_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(config)
        self._client = client
        self._cache: DecodeCache = cache if cache is not None else MemoryDecodeCache()
        self._timeout = timeout
        self._interval = max(0.0, request_interval_seconds)
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: float | None = None
        self._locale = _locale_from_url(config.url)

    def _throttle(self) -> None:
        if self._interval <= 0:
            return
        if self._last_request_at is not None:
            elapsed = self._monotonic() - self._last_request_at
            wait = self._interval - elapsed
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._monotonic()

    def _decode(self, client: httpx.Client, wrapper_url: str) -> str:
        wrapper = _wrapper_parts(wrapper_url)
        if wrapper is None:
            raise DecodeError("not a Google News wrapper URL")
        _, article_id = wrapper
        canonical_wrapper = f"https://news.google.com/rss/articles/{article_id}"
        params = {"hl": self._locale.hl, "gl": self._locale.gl, "ceid": self._locale.ceid}

        self._throttle()
        try:
            page = client.get(
                canonical_wrapper,
                params=params,
                headers=_WRAPPER_HEADERS,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise DecodeError(f"wrapper request failed: {exc}") from exc
        if page.status_code == 429:
            raise DecodeError("wrapper returned HTTP 429")
        if not 200 <= page.status_code < 400:
            raise DecodeError(f"wrapper returned HTTP {page.status_code}")
        signature, timestamp = _parse_wrapper_page(page.text)

        body = _build_batch_body(article_id, timestamp, signature, self._locale)
        self._throttle()
        try:
            response = client.post(
                BATCH_URL,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                    "Accept": "*/*",
                },
                content=body,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise DecodeError(f"batchexecute request failed: {exc}") from exc
        if response.status_code == 429:
            raise DecodeError("batchexecute returned HTTP 429")
        if not 200 <= response.status_code < 400:
            raise DecodeError(f"batchexecute returned HTTP {response.status_code}")
        return _parse_batch_response(response.text)

    def _resolve(self, client: httpx.Client, wrapper_url: str) -> str | None:
        key = _cache_key(wrapper_url)
        record = self._cache.get(key)
        if record is not None:
            return record.decoded_url
        try:
            decoded_url = self._decode(client, wrapper_url)
        except DecodeError as exc:
            error = str(exc)
            logger.warning("google news: keeping headline-only for %s (%s)", wrapper_url, error)
            self._cache.put(key, decoded_url=None, error=error)
            return None
        self._cache.put(key, decoded_url=decoded_url, error=None)
        return decoded_url

    def _fetch_items(self, client: httpx.Client) -> list[RawItem]:
        rss_items = RSSAdapter(self.config, client=client, timeout=self._timeout).fetch_items()
        resolved: list[RawItem] = []
        for item in rss_items:
            if not is_google_news_wrapper(item.url):
                resolved.append(item)
                continue
            decoded_url = self._resolve(client, item.url)
            resolved.append(
                RawItem(
                    url=decoded_url or item.url,
                    title=item.title,
                    # Google News RSS only carries the headline/source markup, never article text.
                    text=None,
                    published_at=item.published_at,
                )
            )
        return resolved

    def fetch_items(self) -> list[RawItem]:
        if self._client is not None:
            return self._fetch_items(self._client)
        with make_http_client(self._timeout) as client:
            return self._fetch_items(client)
