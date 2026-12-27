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
    type: Literal["rss", "google_news"] = "rss"
    url: str
    language: Literal["fa", "en"]
    enabled: bool = True
    fetch_interval_seconds: int = Field(default=300, gt=0)
    # False for feed-only sources (never fetch article pages for them).
    fetch_pages: bool = True
    # "guid" reads the item URL from <guid>/<id> when it is an absolute URL
    # (Khabar Online: its <link> is an unreliable redirector); "link" uses <link>.
    url_from: Literal["link", "guid"] = "link"

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("url must be an absolute http(s) URL")
        return value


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
