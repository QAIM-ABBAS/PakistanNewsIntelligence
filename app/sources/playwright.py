"""Playwright listing adapter: render a listing page, then open linked articles.

The listing page and article pages are rendered in headless Chromium so
JavaScript-rendered pages work. Every visited URL is checked against robots.txt
unless the source explicitly sets `ignore_robots: true` in `sources.yaml`.
Requests are paced by `site_delay_seconds`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura

from app.sources.base import RawItem, SourceAdapter
from app.sources.config import SourceConfig
from app.sources.urls import InvalidURL, normalize_url

ROBOTS_AGENT = "PakistanNewsAgent"
ROBOTS_TIMEOUT_SECONDS = 20.0
ROBOTS_HEADERS = {"User-Agent": "PakistanNewsAgent/0.1 (+Playwright listing scraper)"}

logger = logging.getLogger(__name__)


class PlaywrightError(Exception):
    """The listing page could not be rendered or read."""


@dataclass(frozen=True, slots=True)
class ListingLink:
    url: str
    title: str


@dataclass(frozen=True, slots=True)
class ArticleSnapshot:
    text: str | None
    title_candidates: tuple[str, ...] = ()
    published_candidates: tuple[str, ...] = ()


class BrowserSession(Protocol):
    def __enter__(self) -> BrowserSession: ...

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None: ...

    def fetch_links(self, url: str, *, selector: str, timeout_ms: int) -> list[ListingLink]: ...

    def fetch_article(
        self,
        url: str,
        *,
        text_selector: str | None,
        title_selector: str | None,
        published_at_selector: str | None,
        timeout_ms: int,
    ) -> ArticleSnapshot: ...


class PlaywrightBrowserSession:
    """One headless Chromium session reused for a listing and its articles."""

    def __init__(self, *, timeout_ms: int) -> None:
        self._timeout_ms = timeout_ms
        self._playwright: object | None = None
        self._browser: object | None = None
        self._context: object | None = None
        self._page: object | None = None

    def __enter__(self) -> PlaywrightBrowserSession:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise PlaywrightError(
                "playwright is not installed; run `pip install playwright` and "
                "`playwright install chromium`"
            ) from exc
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True)
            self._context = self._browser.new_context(
                locale="fa-IR",
                timezone_id="Asia/Tehran",
            )
            self._context.route(
                "**/*",
                lambda route: (
                    route.abort()
                    if route.request.resource_type in {"image", "media", "font"}
                    else route.continue_()
                ),
            )
            self._page = self._context.new_page()
        except Exception as exc:
            self.close()
            raise PlaywrightError(
                "could not launch Chromium; run `playwright install chromium`"
            ) from exc
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        for name in ("_context", "_browser"):
            resource = getattr(self, name)
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
                setattr(self, name, None)
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        self._page = None

    def _require_page(self) -> object:
        if self._page is None:
            raise PlaywrightError("browser session is not started")
        return self._page

    def fetch_links(self, url: str, *, selector: str, timeout_ms: int) -> list[ListingLink]:
        page = self._require_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_selector(selector, timeout=timeout_ms)
            rows = page.eval_on_selector_all(
                selector,
                """(elements) => elements.map((el) => {
                    const anchor = el.tagName === 'A' ? el : el.querySelector('a');
                    if (!anchor) return null;
                    const text = (anchor.innerText || anchor.textContent || '')
                        .replace(/\\s+/g, ' ').trim();
                    const title = text || (anchor.getAttribute('title') || '').trim();
                    return {url: anchor.href, title: title};
                })""",
            )
        except Exception as exc:
            raise PlaywrightError(f"failed to load listing {url}: {exc}") from exc
        links: list[ListingLink] = []
        if not isinstance(rows, list):
            return links
        for row in rows:
            if not isinstance(row, dict):
                continue
            href = row.get("url")
            title = row.get("title")
            if not isinstance(href, str) or not href.strip():
                continue
            links.append(
                ListingLink(
                    url=href.strip(),
                    title=title.strip() if isinstance(title, str) else "",
                )
            )
        return links

    def fetch_article(
        self,
        url: str,
        *,
        text_selector: str | None,
        title_selector: str | None,
        published_at_selector: str | None,
        timeout_ms: int,
    ) -> ArticleSnapshot:
        page = self._require_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            wait_selector = text_selector or title_selector or published_at_selector
            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=timeout_ms)
                except Exception:
                    pass
            data = page.evaluate(
                """(args) => {
                    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                    const pick = (sel) => {
                        if (!sel) return '';
                        const el = document.querySelector(sel);
                        if (!el) return '';
                        return clean(el.innerText || el.textContent || '');
                    };
                    const blockText = (sel) => {
                        if (!sel) return '';
                        const el = document.querySelector(sel);
                        if (!el) return '';
                        return (el.innerText || el.textContent || '')
                            .split(/\\n+/)
                            .map((line) => clean(line))
                            .filter(Boolean)
                            .join('\\n\\n');
                    };
                    const text = blockText(args.textSelector);
                    const titles = [];
                    if (args.titleSelector) titles.push(pick(args.titleSelector));
                    const h1 = document.querySelector('h1');
                    if (h1) titles.push(clean(h1.innerText || h1.textContent));
                    const ogTitle = document.querySelector(
                        'meta[property="og:title"], meta[name="twitter:title"]'
                    );
                    if (ogTitle) titles.push(clean(ogTitle.getAttribute('content')));
                    if (document.title) titles.push(clean(document.title));

                    const published = [];
                    const metaSelectors = [
                        'meta[property="article:published_time"]',
                        'meta[name="article:published_time"]',
                        'meta[property="og:published_time"]',
                        'meta[name="pubdate"]',
                        'meta[name="publishdate"]',
                        'meta[name="date"]',
                        'meta[itemprop="datePublished"]',
                    ];
                    for (const sel of metaSelectors) {
                        const el = document.querySelector(sel);
                        if (el) {
                            const content = el.getAttribute('content');
                            if (content) published.push(content.trim());
                        }
                    }
                    for (const time of document.querySelectorAll('time[datetime]')) {
                        const dt = time.getAttribute('datetime');
                        if (dt) published.push(dt.trim());
                    }
                    for (const script of document.querySelectorAll(
                        'script[type="application/ld+json"]'
                    )) {
                        try {
                            const parsed = JSON.parse(script.textContent || '');
                            const stack = Array.isArray(parsed) ? [...parsed] : [parsed];
                            while (stack.length) {
                                const node = stack.pop();
                                if (!node || typeof node !== 'object') continue;
                                if (Array.isArray(node)) {
                                    stack.push(...node);
                                    continue;
                                }
                                for (const key of ['datePublished', 'dateCreated']) {
                                    const value = node[key];
                                    if (typeof value === 'string' && value.trim()) {
                                        published.push(value.trim());
                                    }
                                }
                                if (node['@graph']) stack.push(node['@graph']);
                            }
                        } catch (e) {}
                    }
                    if (args.publishedSelector) {
                        const el = document.querySelector(args.publishedSelector);
                        if (el) {
                            const value = el.getAttribute('datetime')
                                || el.getAttribute('content')
                                || el.innerText
                                || el.textContent;
                            if (value) published.push(clean(value));
                        }
                    }
                    return {text: text, titles: titles, published: published};
                }""",
                {
                    "textSelector": text_selector,
                    "titleSelector": title_selector,
                    "publishedSelector": published_at_selector,
                },
            )
        except Exception as exc:
            raise PlaywrightError(f"failed to load article {url}: {exc}") from exc

        text = ""
        titles: list[str] = []
        published: list[str] = []
        if isinstance(data, dict):
            raw_text = data.get("text")
            if isinstance(raw_text, str):
                text = raw_text.strip()
            raw_titles = data.get("titles")
            if isinstance(raw_titles, list):
                titles = [
                    item.strip() for item in raw_titles if isinstance(item, str) and item.strip()
                ]
            raw_published = data.get("published")
            if isinstance(raw_published, list):
                published = [
                    item.strip() for item in raw_published if isinstance(item, str) and item.strip()
                ]
        if not text:
            try:
                extracted = trafilatura.extract(
                    page.content(),
                    url=url,
                    output_format="txt",
                    include_comments=False,
                    include_tables=False,
                    favor_recall=True,
                )
            except Exception:
                extracted = None
            if extracted:
                text = extracted.strip()
        return ArticleSnapshot(
            text=text or None,
            title_candidates=tuple(dict.fromkeys(titles)),
            published_candidates=tuple(dict.fromkeys(published)),
        )


class _RobotsPolicy:
    def __init__(self, client: httpx.Client, *, timeout: float = ROBOTS_TIMEOUT_SECONDS) -> None:
        self._client = client
        self._timeout = timeout
        self._cache: dict[str, RobotFileParser | bool] = {}

    def _load(self, origin: str) -> RobotFileParser | bool:
        robots_url = f"{origin}/robots.txt"
        try:
            response = self._client.get(robots_url, timeout=self._timeout)
        except httpx.HTTPError as exc:
            logger.warning("robots.txt unreachable for %s: %s", origin, exc)
            return False
        if response.status_code == 200:
            parser = RobotFileParser()
            parser.set_url(robots_url)
            try:
                parser.parse(response.text.splitlines())
            except Exception as exc:
                logger.warning("could not parse robots.txt for %s: %s", origin, exc)
                return False
            return parser
        if 400 <= response.status_code < 500 and response.status_code != 429:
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
        policy = self._cache.get(origin)
        if policy is None:
            policy = self._load(origin)
            self._cache[origin] = policy
        if isinstance(policy, bool):
            return policy
        return policy.can_fetch(ROBOTS_AGENT, url)


_DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def _ascii_digits(value: str) -> str:
    return value.translate(_DIGIT_TRANSLATION)


def parse_published_at(candidates: tuple[str, ...]) -> datetime | None:
    """Parse the first usable publication timestamp and normalize it to UTC."""
    for raw in candidates:
        text = _ascii_digits(raw.strip()).strip()
        if not text:
            continue
        iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed = datetime.fromisoformat(iso_candidate)
        except ValueError:
            parsed = None
        if parsed is None:
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                parsed = None
        if parsed is None:
            continue
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


class PlaywrightAdapter(SourceAdapter):
    """Render a listing page and open each linked article page."""

    def __init__(
        self,
        config: SourceConfig,
        *,
        client: httpx.Client | None = None,
        session_factory: Callable[[], BrowserSession] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        log: logging.Logger | None = None,
    ) -> None:
        super().__init__(config)
        if config.type != "playwright":
            raise ValueError("PlaywrightAdapter requires a playwright source")
        if not config.listing_link_selector:
            raise ValueError("playwright sources require listing_link_selector")
        self._client = client
        self._session_factory = session_factory or (
            lambda: PlaywrightBrowserSession(timeout_ms=int(config.page_timeout_seconds * 1000))
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self._log = log or logger
        self._last_navigation_at: float | None = None

    def _throttle(self) -> None:
        delay = self.config.site_delay_seconds
        if delay <= 0:
            return
        if self._last_navigation_at is not None:
            wait = delay - (self._monotonic() - self._last_navigation_at)
            if wait > 0:
                self._sleep(wait)
        self._last_navigation_at = self._monotonic()

    def _unique_links(self, links: list[ListingLink]) -> list[ListingLink]:
        unique: list[ListingLink] = []
        seen: set[str] = set()
        for link in links:
            url = link.url.strip()
            if not url:
                continue
            try:
                key = normalize_url(url)
            except InvalidURL:
                self._log.warning("playwright: skipping invalid URL %r", url)
                continue
            if key in seen:
                continue
            seen.add(key)
            title = " ".join(link.title.split())
            unique.append(ListingLink(url=url, title=title))
            if len(unique) >= self.config.max_items:
                break
        return unique

    def fetch_items(self) -> list[RawItem]:
        selector = self.config.listing_link_selector
        if not selector:
            raise PlaywrightError("playwright source has no listing_link_selector")
        timeout_ms = int(self.config.page_timeout_seconds * 1000)
        robots: _RobotsPolicy | None = None
        close_client = False
        client = self._client
        if not self.config.ignore_robots:
            if client is None:
                client = httpx.Client(
                    timeout=ROBOTS_TIMEOUT_SECONDS,
                    follow_redirects=True,
                    headers=ROBOTS_HEADERS,
                )
                close_client = True
            robots = _RobotsPolicy(client, timeout=ROBOTS_TIMEOUT_SECONDS)

        try:
            if robots is not None and not robots.can_fetch(self.config.url):
                raise PlaywrightError(f"robots.txt disallows listing URL: {self.config.url}")
            with self._session_factory() as session:
                self._throttle()
                try:
                    links = session.fetch_links(
                        self.config.url, selector=selector, timeout_ms=timeout_ms
                    )
                except PlaywrightError:
                    raise
                except Exception as exc:
                    raise PlaywrightError(f"failed to load listing: {exc}") from exc

                items: list[RawItem] = []
                for link in self._unique_links(links):
                    if robots is not None and not robots.can_fetch(link.url):
                        self._log.info("robots.txt disallows article page: %s", link.url)
                        continue
                    self._throttle()
                    try:
                        snapshot = session.fetch_article(
                            link.url,
                            text_selector=self.config.article_text_selector,
                            title_selector=self.config.article_title_selector,
                            published_at_selector=self.config.published_at_selector,
                            timeout_ms=timeout_ms,
                        )
                    except Exception as exc:
                        self._log.warning(
                            "playwright: skipping article after fetch failed for %s: %s",
                            link.url,
                            exc,
                        )
                        continue

                    title = link.title
                    if not title:
                        title = next((value for value in snapshot.title_candidates if value), "")
                    if not title:
                        self._log.warning("playwright: skipping link without title: %s", link.url)
                        continue
                    items.append(
                        RawItem(
                            url=link.url,
                            title=title,
                            text=snapshot.text,
                            published_at=parse_published_at(snapshot.published_candidates),
                        )
                    )
                return items
        finally:
            if close_client and client is not None:
                client.close()
