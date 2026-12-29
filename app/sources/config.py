"""Loading and validating `config/sources.yaml`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class SourceConfig(BaseModel):
    """One configured source. Adding an RSS source means adding an entry here."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", min_length=2, max_length=64)
    name: str = Field(min_length=1)
    type: Literal["rss", "google_news", "playwright"] = "rss"
    url: str
    language: Literal["fa", "en"]
    enabled: bool = True
    fetch_interval_seconds: int = Field(default=300, gt=0)
    # False for feed-only sources (never fetch article pages for them).
    fetch_pages: bool = True
    # "guid" reads the item URL from <guid>/<id> when it is an absolute URL
    # (Khabar Online: its <link> is an unreliable redirector); "link" uses <link>.
    url_from: Literal["link", "guid"] = "link"
    # Playwright sources: render the listing page and open each linked article.
    listing_link_selector: str | None = None
    article_text_selector: str | None = None
    article_title_selector: str | None = None
    published_at_selector: str | None = None
    max_items: int = Field(default=20, gt=0)
    site_delay_seconds: float = Field(default=2.0, ge=0)
    page_timeout_seconds: float = Field(default=30.0, gt=0)
    # Explicit per-source override; robots.txt stays respected by default.
    ignore_robots: bool = False
    # Browser persona/profile (Playwright sources). Relative profile paths are
    # resolved from the working directory; default is per source id.
    browser_channel: str | None = None
    browser_locale: str | None = None
    browser_timezone: str | None = None
    accept_language: str | None = None
    user_agent: str | None = None
    browser_profile_dir: str | None = None

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("url must be an absolute http(s) URL")
        return value

    @field_validator(
        "listing_link_selector",
        "article_text_selector",
        "article_title_selector",
        "published_at_selector",
        "browser_channel",
        "browser_locale",
        "browser_timezone",
        "accept_language",
        "user_agent",
        "browser_profile_dir",
    )
    @classmethod
    def _clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _check_playwright_selector(self) -> SourceConfig:
        if self.type == "playwright" and not self.listing_link_selector:
            raise ValueError("playwright sources require listing_link_selector")
        return self


class SourcesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[SourceConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> SourcesFile:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for source in self.sources:
            if source.id in seen:
                duplicates.add(source.id)
            seen.add(source.id)
        if duplicates:
            raise ValueError(f"duplicate source id(s): {', '.join(sorted(duplicates))}")
        return self


def load_sources_config(path: str | Path) -> list[SourceConfig]:
    """Read and validate the sources file. Raises FileNotFoundError or ValueError."""
    config_path = Path(path)
    text = config_path.read_text(encoding="utf-8")
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{config_path}: invalid YAML: {exc}") from exc
    if raw is None:
        raise ValueError(f"{config_path}: file is empty")
    try:
        parsed = SourcesFile.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"{config_path}: invalid sources config:\n{exc}") from exc
    return list(parsed.sources)


def enabled_sources(configs: Sequence[SourceConfig]) -> list[SourceConfig]:
    return [config for config in configs if config.enabled]
