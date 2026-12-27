"""RSS/Atom adapter: fetch with httpx, parse with feedparser, emit RawItems."""

from __future__ import annotations

import html
import logging
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

import feedparser
import httpx

from app.sources.base import RawItem, SourceAdapter
from app.sources.config import SourceConfig

DEFAULT_TIMEOUT_SECONDS = 25.0
USER_AGENT = "PakistanNewsAgent/0.1 (+RSS reader)"
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, "
    "text/xml;q=0.8, */*;q=0.1",
}

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_WS_RE = re.compile(r"\s+")

logger = logging.getLogger(__name__)


class FeedError(Exception):
    """The feed could not be fetched, or the response is not an RSS/Atom feed."""


def make_http_client(timeout: float = DEFAULT_TIMEOUT_SECONDS) -> httpx.Client:
    """Shared HTTP client: timeouts, redirects and an honest bot User-Agent."""
    return httpx.Client(timeout=timeout, follow_redirects=True, headers=DEFAULT_HEADERS)


def html_to_text(fragment: str | None) -> str:
    """Turn a feed HTML/text fragment into single-line plain text."""
    if not fragment:
        return ""
    without_scripts = _SCRIPT_STYLE_RE.sub(" ", fragment)
    without_tags = _TAG_RE.sub(" ", without_scripts)
    return _WS_RE.sub(" ", html.unescape(without_tags)).strip()


def _absolute_url(value: object, base_url: str) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("/"):
        return urljoin(base_url, text)
    return ""


def _entry_datetime(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if not parsed:
            continue
        try:
            return datetime(
                parsed[0],
                parsed[1],
                parsed[2],
                parsed[3],
                parsed[4],
                parsed[5],
                tzinfo=UTC,
            )
        except (TypeError, ValueError, IndexError):
            continue
    return None


def _entry_text(entry: Any) -> str | None:
    candidates: list[str] = []
    summary = entry.get("summary")
    if isinstance(summary, str):
        candidates.append(html_to_text(summary))
    blocks = entry.get("content")
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict):
                value = block.get("value")
                if isinstance(value, str):
                    candidates.append(html_to_text(value))
    texts = [text for text in candidates if text]
    if not texts:
        return None
    return max(texts, key=len)


class RSSAdapter(SourceAdapter):
    """Fetch one RSS/Atom feed and yield its entries as RawItems.

    Network and parsing errors raise `FeedError`; the collection layer isolates
    them per source. Entries without a usable link or title are skipped.
    """

    def __init__(
        self,
        config: SourceConfig,
        *,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(config)
        self._client = client
        self._timeout = timeout

    def _fetch_feed(self) -> bytes:
        try:
            if self._client is not None:
                response = self._client.get(self.config.url, headers=DEFAULT_HEADERS)
            else:
                with make_http_client(self._timeout) as client:
                    response = client.get(self.config.url, headers=DEFAULT_HEADERS)
        except httpx.HTTPError as exc:
            raise FeedError(f"fetching feed failed: {exc}") from exc
        if response.status_code >= 400:
            raise FeedError(f"feed returned HTTP {response.status_code}")
        return response.content

    def _entry_url(self, entry: Any) -> str:
        if self.config.url_from == "guid":
            from_guid = _absolute_url(entry.get("id"), self.config.url)
            if from_guid:
                return from_guid
        return _absolute_url(entry.get("link"), self.config.url)

    def fetch_items(self) -> list[RawItem]:
        content = self._fetch_feed()
        try:
            feed = feedparser.parse(content)
        except Exception as exc:  # feedparser normally reports errors via bozo
            raise FeedError(f"feed could not be parsed: {exc}") from exc
        entries = list(feed.get("entries") or [])
        if not entries and not feed.get("version"):
            reason = feed.get("bozo_exception")
            detail = f": {reason}" if reason else ""
            raise FeedError(f"response is not a valid RSS/Atom feed{detail}")

        items: list[RawItem] = []
        for entry in entries:
            url = self._entry_url(entry)
            title = html_to_text(entry.get("title"))
            if not url or not title:
                logger.debug("skipping feed entry without link/title in %s", self.config.id)
                continue
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    text=_entry_text(entry),
                    published_at=_entry_datetime(entry),
                )
            )
        return items
