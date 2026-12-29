"""Playwright listing adapter: render a listing page, then open linked articles.

The listing page and article pages are rendered in headless Chromium so
JavaScript-rendered pages work. Every visited URL is checked against robots.txt
unless the source explicitly sets `ignore_robots: true` in `sources.yaml`.
Requests are paced by `site_delay_seconds`.
"""

from __future__ import annotations

import logging
import platform
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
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
DEFAULT_BROWSER_PROFILES_DIR = Path(".playwright-profiles")
DEFAULT_LOCALES = {"fa": "fa-IR", "en": "en-US"}
_UA_CHROME_VERSION = re.compile(r"Chrome/(\d+)")

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlatformProfile:
    name: str
    js_platform: str
    ua_platform: str
    platform_version: str
    architecture: str
    bitness: str
    wow64: bool = False


def detect_platform_profile() -> PlatformProfile:
    system = platform.system()
    machine = platform.machine().lower()
    is_arm = machine in {"arm64", "aarch64"}
    bitness = "64" if sys.maxsize > 2**32 else "32"
    if system == "Windows":
        return PlatformProfile(
            name="Windows",
            js_platform="Win32",
            ua_platform="Windows NT 10.0; Win64; x64",
            platform_version="10.0.0",
            architecture="arm" if is_arm else "x86",
            bitness=bitness,
        )
    if system == "Darwin":
        return PlatformProfile(
            name="macOS",
            js_platform="MacIntel",
            ua_platform="Macintosh; Intel Mac OS X 10_15_7",
            platform_version="14.0.0",
            architecture="arm" if is_arm else "x86",
            bitness="64",
        )
    return PlatformProfile(
        name="Linux",
        js_platform="Linux x86_64",
        ua_platform="X11; Linux x86_64",
        platform_version="",
        architecture="arm" if is_arm else "x86",
        bitness=bitness,
    )


def default_locale(language: str) -> str:
    return DEFAULT_LOCALES.get(language, "en-US")


def _default_accept_language(locale: str) -> str:
    tags: list[str] = []
    if locale:
        tags.append(locale)
    base = locale.split("-", 1)[0] if locale else ""
    if base and base not in tags:
        tags.append(base)
    for fallback in ("en-US", "en"):
        if fallback not in tags and fallback.split("-", 1)[0] not in tags:
            tags.append(fallback)
    return ",".join(tags)


def normalize_accept_language(value: str | None, *, locale: str) -> str:
    """Return Chrome-style language tags without q-values (Chrome adds those)."""
    source = value.strip() if value else ""
    if not source:
        return _default_accept_language(locale)
    tags: list[str] = []
    seen: set[str] = set()
    for part in source.split(","):
        tag = part.split(";", 1)[0].strip()
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return ",".join(tags) if tags else _default_accept_language(locale)


def resolve_profile_dir(config: SourceConfig) -> Path:
    if config.browser_profile_dir:
        return Path(config.browser_profile_dir).expanduser()
    return DEFAULT_BROWSER_PROFILES_DIR / config.id


def build_user_agent(browser_version: str, profile: PlatformProfile) -> str:
    major = browser_version.strip().split(".", 1)[0] or "0"
    return (
        f"Mozilla/5.0 ({profile.ua_platform}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def build_user_agent_metadata(
    browser_version: str,
    profile: PlatformProfile,
    *,
    google_chrome: bool,
    user_agent: str,
) -> dict[str, object]:
    major_match = _UA_CHROME_VERSION.search(user_agent)
    major = major_match.group(1) if major_match else browser_version.strip().split(".", 1)[0]
    full_version = browser_version.strip() or f"{major}.0.0.0"
    if full_version.split(".", 1)[0] != major:
        full_version = f"{major}.0.0.0"
    brands: list[dict[str, str]] = [
        {"brand": "Chromium", "version": major},
        {"brand": "Not.A/Brand", "version": "24"},
    ]
    full_version_list: list[dict[str, str]] = [
        {"brand": "Chromium", "version": full_version},
    ]
    if google_chrome:
        brands.append({"brand": "Google Chrome", "version": major})
        full_version_list.append({"brand": "Google Chrome", "version": full_version})
    return {
        "brands": brands,
        "fullVersionList": full_version_list,
        "fullVersion": full_version,
        "platform": profile.name,
        "platformVersion": profile.platform_version,
        "architecture": profile.architecture,
        "model": "",
        "mobile": False,
        "bitness": profile.bitness,
        "wow64": profile.wow64,
    }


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
    """One persistent headless browser profile reused for a source's fetches."""

    def __init__(
        self,
        *,
        profile_dir: Path,
        timeout_ms: int,
        channel: str | None = None,
        locale: str = "fa-IR",
        timezone_id: str | None = None,
        accept_language: str | None = None,
        user_agent: str | None = None,
        platform_profile: PlatformProfile | None = None,
    ) -> None:
        self._profile_dir = Path(profile_dir)
        self._timeout_ms = timeout_ms
        self._channel = channel or None
        self._locale = locale
        self._timezone_id = timezone_id
        self._accept_language = accept_language
        self._user_agent = user_agent
        self._platform_profile = platform_profile
        self._playwright: object | None = None
        self._context: object | None = None
        self._page: object | None = None
        self._cdp: object | None = None

    def __enter__(self) -> PlaywrightBrowserSession:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise PlaywrightError(
                "playwright is not installed; run `pip install playwright` and "
                "`playwright install chromium`"
            ) from exc
        try:
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            self._playwright = sync_playwright().start()
            launch_kwargs: dict[str, object] = {
                "user_data_dir": str(self._profile_dir),
                "headless": True,
                "locale": self._locale,
            }
            if self._channel:
                launch_kwargs["channel"] = self._channel
            if self._timezone_id:
                launch_kwargs["timezone_id"] = self._timezone_id
            context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
            self._context = context
            self._page = context.pages[0] if context.pages else context.new_page()
            self._apply_browser_identity()
        except Exception as exc:
            self.close()
            raise PlaywrightError(
                f"could not launch Chromium with profile {self._profile_dir}: {exc}"
            ) from exc
        return self

    def _apply_browser_identity(self) -> None:
        page = self._page
        context = self._context
        if page is None or context is None:
            raise PlaywrightError("browser session is not started")
        cdp = context.new_cdp_session(page)
        self._cdp = cdp
        version_info = cdp.send("Browser.getVersion")
        product = str(version_info.get("product", ""))
        if "/" in product:
            browser_version = product.split("/", 1)[1]
        else:
            browser_version = str(version_info.get("revision", "0"))
        profile = self._platform_profile or detect_platform_profile()
        user_agent = self._user_agent or build_user_agent(browser_version, profile)
        google_chrome = self._channel == "chrome" or product.startswith("Chrome/")
        cdp.send(
            "Emulation.setUserAgentOverride",
            {
                "userAgent": user_agent,
                "acceptLanguage": normalize_accept_language(
                    self._accept_language, locale=self._locale
                ),
                "platform": profile.js_platform,
                "userAgentMetadata": build_user_agent_metadata(
                    browser_version,
                    profile,
                    google_chrome=google_chrome,
                    user_agent=user_agent,
                ),
            },
        )

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        if self._cdp is not None:
            try:
                self._cdp.detach()
            except Exception:
                pass
            self._cdp = None
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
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


def make_browser_session(config: SourceConfig) -> PlaywrightBrowserSession:
    return PlaywrightBrowserSession(
        profile_dir=resolve_profile_dir(config),
        timeout_ms=int(config.page_timeout_seconds * 1000),
        channel=config.browser_channel,
        locale=config.browser_locale or default_locale(config.language),
        timezone_id=config.browser_timezone,
        accept_language=config.accept_language,
        user_agent=config.user_agent,
    )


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
        self._session_factory = session_factory or (lambda: make_browser_session(config))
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
