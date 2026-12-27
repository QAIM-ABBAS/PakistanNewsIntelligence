"""Web page fetching and article text extraction for the extract stage.

Respects robots.txt (cached per origin), enforces a timeout and a per-host delay
between HTTP requests, and returns `None` for any page it cannot or may not use.
It never attempts to bypass paywalls or bot blocks.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura

logger = logging.getLogger(__name__)

PAGE_USER_AGENT = "PakistanNewsAgent/0.1 (+article extractor)"
ROBOTS_AGENT = "PakistanNewsAgent"
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_SITE_DELAY_SECONDS = 2.0
DEFAULT_MAX_PAGE_BYTES = 2_000_000
PAGE_HEADERS = {
    "User-Agent": PAGE_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
}
_HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})


class PageExtractor(Protocol):
    def extract_text(self, url: str) -> str | None: ...


def make_page_client(timeout: float = DEFAULT_TIMEOUT_SECONDS) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=True, headers=PAGE_HEADERS)


def _default_extract(html_text: str, url: str) -> str | None:
    return trafilatura.extract(
        html_text,
        url=url,
        output_format="txt",
        include_comments=False,
        include_tables=False,
        favor_recall=True,
    )


class WebPageExtractor:
    """Fetch one page and extract its main article text, with robots and rate limits."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        site_delay_seconds: float = DEFAULT_SITE_DELAY_SECONDS,
        max_page_bytes: int = DEFAULT_MAX_PAGE_BYTES,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        extract_fn: Callable[[str, str], str | None] = _default_extract,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        if site_delay_seconds < 0:
            raise ValueError("site_delay_seconds must be >= 0")
        if max_page_bytes <= 0:
            raise ValueError("max_page_bytes must be > 0")
        self._client = client
        self._timeout = timeout
        self._site_delay = site_delay_seconds
        self._max_page_bytes = max_page_bytes
        self._sleep = sleep
        self._monotonic = monotonic
        self._extract_fn = extract_fn
        self._last_request_at: dict[str, float] = {}
        # origin -> RobotFileParser, or a bool (True = allow all, False = disallow all).
        self._robots: dict[str, RobotFileParser | bool] = {}

    def _throttle(self, host: str) -> None:
        if self._site_delay <= 0:
            return
        last = self._last_request_at.get(host)
        if last is not None:
            wait = self._site_delay - (self._monotonic() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at[host] = self._monotonic()

    def _robots_url(self, origin: str) -> str:
        return f"{origin}/robots.txt"

    def _load_robots(self, origin: str, host: str) -> RobotFileParser | bool:
        robots_url = self._robots_url(origin)
        self._throttle(host)
        try:
            response = self._client.get(robots_url, timeout=self._timeout)
        except httpx.HTTPError as exc:
            # RFC 9309: unreachable robots.txt is treated as disallow-all.
            logger.warning("robots.txt unreachable for %s: %s", origin, exc)
            return False
        if response.status_code == 200:
            parser = RobotFileParser()
            parser.set_url(robots_url)
            try:
                parser.parse(response.text.splitlines())
            except Exception as exc:  # malformed robots.txt: be conservative
                logger.warning("could not parse robots.txt for %s: %s", origin, exc)
                return False
            return parser
        if 400 <= response.status_code < 500 and response.status_code != 429:
            # Unavailable robots.txt (e.g. 404) means no restrictions.
            return True
        logger.warning(
            "robots.txt for %s returned HTTP %d; skipping page fetches",
            origin,
            response.status_code,
        )
        return False

    def can_fetch(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return False
        origin = f"{parts.scheme}://{parts.netloc}"
        policy = self._robots.get(origin)
        if policy is None:
            policy = self._load_robots(origin, parts.hostname.lower())
            self._robots[origin] = policy
        if isinstance(policy, bool):
            return policy
        return policy.can_fetch(ROBOTS_AGENT, url)

    def extract_text(self, url: str) -> str | None:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return None
        host = parts.hostname.lower()
        if not self.can_fetch(url):
            logger.info("robots.txt disallows page fetch: %s", url)
            return None

        self._throttle(host)
        try:
            response = self._client.get(url, timeout=self._timeout)
        except httpx.HTTPError as exc:
            logger.warning("page fetch failed for %s: %s", url, exc)
            return None
        if response.status_code != 200:
            logger.info("page fetch skipped for %s: HTTP %d", url, response.status_code)
            return None
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type and content_type not in _HTML_CONTENT_TYPES:
            logger.info("page fetch skipped for %s: content-type %s", url, content_type)
            return None
        if len(response.content) > self._max_page_bytes:
            logger.info("page fetch skipped for %s: response larger than limit", url)
            return None

        try:
            extracted = self._extract_fn(response.text, url)
        except Exception as exc:
            logger.warning("article extraction failed for %s: %s", url, exc)
            return None
        if not extracted:
            return None
        text = extracted.strip()
        return text or None
