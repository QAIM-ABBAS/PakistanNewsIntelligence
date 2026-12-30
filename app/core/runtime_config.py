"""Database-backed runtime configuration with safe file/env fallback.

`config_versions` rows are immutable snapshots (settings, sources, filters,
prompt references, template). The fetcher, processor and bot reload the active
snapshot at the start of each cycle, and each item pins the snapshot it was
fetched under (`items.config_version_id`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.scoring import SCORING_PROMPT_PATH, SCORING_PROMPT_VERSION
from app.ai.writing import WRITING_PROMPT_PATH, WRITING_PROMPT_VERSION
from app.core.filters import FiltersConfig, load_filters_config
from app.core.settings import Settings
from app.db.models import ConfigVersion, Item
from app.db.repositories import Repositories
from app.publishing.templates import DEFAULT_POST_TEMPLATE
from app.sources.config import SourceConfig, SourcesFile, load_sources_config

# Editable settings: env key -> Settings field. Secrets and infrastructure
# (database, API base URLs, keys, file paths, backup timers) stay in `.env`.
EDITABLE_SETTING_FIELDS: dict[str, str] = {
    "LOG_LEVEL": "log_level",
    "COLLECTION_MAX_AGE_HOURS": "collection_max_age_hours",
    "EXTRACT_MIN_CHARS": "extract_min_chars",
    "EXTRACT_TIMEOUT_SECONDS": "extract_timeout_seconds",
    "EXTRACT_SITE_DELAY_SECONDS": "extract_site_delay_seconds",
    "EMBED_PROVIDER": "embed_provider",
    "JINA_EMBEDDING_MODEL": "jina_embedding_model",
    "JINA_TIMEOUT_SECONDS": "jina_timeout_seconds",
    "NVIDIA_SCORING_MODEL": "nvidia_scoring_model",
    "NVIDIA_WRITING_MODEL": "nvidia_writing_model",
    "NVIDIA_EMBEDDING_MODEL": "nvidia_embedding_model",
    "NVIDIA_TIMEOUT_SECONDS": "nvidia_timeout_seconds",
    "NVIDIA_MAX_TOKENS": "nvidia_max_tokens",
    "AI_DAILY_SPEND_LIMIT_USD": "ai_daily_spend_limit_usd",
    "NVIDIA_INPUT_PRICE_PER_MILLION_USD": "nvidia_input_price_per_million_usd",
    "NVIDIA_OUTPUT_PRICE_PER_MILLION_USD": "nvidia_output_price_per_million_usd",
    "PUBLISHING_MODE": "publishing_mode",
    "TELEGRAM_CHANNEL_ID": "telegram_channel_id",
    "TELEGRAM_APPROVER_IDS": "telegram_approver_ids",
    "TELEGRAM_TIMEOUT_SECONDS": "telegram_timeout_seconds",
    "TELEGRAM_ADMIN_CHAT_IDS": "telegram_admin_chat_ids",
    "TELEGRAM_ALERT_COOLDOWN_SECONDS": "telegram_alert_cooldown_seconds",
    "ALERT_SOURCE_SILENT_SECONDS": "alert_source_silent_seconds",
    "ALERT_ITEMS_FAILING_WINDOW_SECONDS": "alert_items_failing_window_seconds",
    "ALERT_ITEMS_FAILING_THRESHOLD": "alert_items_failing_threshold",
    "ALERT_QUEUE_MAX_ITEMS": "alert_queue_max_items",
    "ALERT_QUEUE_MAX_AGE_SECONDS": "alert_queue_max_age_seconds",
}

PROMPT_KEYS: tuple[str, ...] = ("scoring", "writing")
DEFAULT_PROMPT_FILES: dict[str, tuple[str, Path]] = {
    "scoring": (SCORING_PROMPT_VERSION, SCORING_PROMPT_PATH),
    "writing": (WRITING_PROMPT_VERSION, WRITING_PROMPT_PATH),
}


@dataclass(frozen=True, slots=True)
class PromptConfig:
    key: str
    version: str
    content: str


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    """One consistent snapshot used per loop cycle (and pinned per item)."""

    version_id: int | None
    settings: Settings
    sources: tuple[SourceConfig, ...]
    filters: FiltersConfig
    prompts: Mapping[str, PromptConfig] = field(default_factory=dict)
    template: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_POST_TEMPLATE))

    def prompt(self, key: str) -> PromptConfig | None:
        return self.prompts.get(key)


def _json_value(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(item) for item in value]
    return value


def settings_to_snapshot(settings: Settings) -> dict[str, object]:
    """Serialize the editable settings as env-key -> JSON-friendly value."""
    snapshot: dict[str, object] = {}
    for env_key, field_name in EDITABLE_SETTING_FIELDS.items():
        snapshot[env_key] = _json_value(getattr(settings, field_name))
    return snapshot


def build_settings(base_settings: Settings, overrides: Mapping[str, object]) -> Settings:
    """Return base env settings with validated DB overrides applied."""
    data: dict[str, Any] = base_settings.model_dump(mode="json")
    for env_key, value in overrides.items():
        field_name = EDITABLE_SETTING_FIELDS.get(env_key)
        if field_name is None:
            raise ValueError(f"setting {env_key!r} is not editable")
        data[field_name] = value
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"invalid settings: {exc}") from exc


def parse_sources_snapshot(raw: object) -> tuple[SourceConfig, ...]:
    if not isinstance(raw, list):
        raise ValueError("config snapshot sources must be a list")
    try:
        parsed = SourcesFile.model_validate({"sources": raw})
    except ValidationError as exc:
        raise ValueError(f"invalid sources in config snapshot: {exc}") from exc
    return tuple(parsed.sources)


def parse_filters_snapshot(raw: object) -> FiltersConfig:
    if not isinstance(raw, dict):
        raise ValueError("config snapshot filters must be an object")
    try:
        return FiltersConfig.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"invalid filters in config snapshot: {exc}") from exc


def default_prompts() -> dict[str, PromptConfig]:
    return {
        key: PromptConfig(key=key, version=version, content=path.read_text(encoding="utf-8"))
        for key, (version, path) in DEFAULT_PROMPT_FILES.items()
    }


def parse_prompt_refs(raw: object) -> dict[str, dict[str, str]]:
    refs: dict[str, dict[str, str]] = {}
    if not isinstance(raw, dict):
        raise ValueError("config snapshot prompts must be an object")
    for key, entry in raw.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            raise ValueError("config snapshot prompts entries must be objects")
        version = entry.get("version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"prompt {key!r} is missing a version")
        refs[key] = {"version": version}
    return refs


def _resolve_prompts(
    repos: Repositories, refs: dict[str, dict[str, str]]
) -> dict[str, PromptConfig]:
    prompts: dict[str, PromptConfig] = {}
    for key, ref in refs.items():
        version = ref["version"]
        row = repos.prompt_versions.get(key, version)
        if row is not None:
            prompts[key] = PromptConfig(key=key, version=row.version, content=row.content)
            continue
        default = DEFAULT_PROMPT_FILES.get(key)
        if default is not None and default[0] == version:
            prompts[key] = PromptConfig(
                key=key, version=version, content=default[1].read_text("utf-8")
            )
            continue
        raise ValueError(f"prompt {key!r} version {version!r} is missing")
    for key, default in default_prompts().items():
        prompts.setdefault(key, default)
    return prompts


def snapshot_from_runtime(runtime: RuntimeConfig) -> dict[str, object]:
    return {
        "settings": settings_to_snapshot(runtime.settings),
        "sources": [source.model_dump(mode="json") for source in runtime.sources],
        "filters": runtime.filters.model_dump(mode="json"),
        "prompts": {key: {"version": prompt.version} for key, prompt in runtime.prompts.items()},
        "template": dict(runtime.template),
    }


def runtime_config_from_version(
    repos: Repositories, version: ConfigVersion, base_settings: Settings
) -> RuntimeConfig:
    snapshot = version.config
    if not isinstance(snapshot, dict):
        raise ValueError(f"config version {version.id} has an invalid snapshot")
    raw_settings = snapshot.get("settings", {})
    if not isinstance(raw_settings, dict):
        raise ValueError(f"config version {version.id} has invalid settings")
    settings = build_settings(base_settings, raw_settings)
    sources = parse_sources_snapshot(snapshot.get("sources"))
    filters = parse_filters_snapshot(snapshot.get("filters"))
    raw_prompts = snapshot.get("prompts")
    if raw_prompts is None:
        prompts = default_prompts()
    else:
        prompts = _resolve_prompts(repos, parse_prompt_refs(raw_prompts))
    raw_template = snapshot.get("template")
    template: dict[str, str] = dict(DEFAULT_POST_TEMPLATE)
    if isinstance(raw_template, dict):
        for key, value in raw_template.items():
            if isinstance(key, str) and isinstance(value, str):
                template[key] = value
    return RuntimeConfig(
        version_id=version.id,
        settings=settings,
        sources=sources,
        filters=filters,
        prompts=prompts,
        template=template,
    )


def build_default_runtime_config(
    base_settings: Settings,
    *,
    version_id: int | None = None,
) -> RuntimeConfig:
    """Fallback when no config snapshot has been seeded yet (preserves old behavior)."""
    sources = tuple(load_sources_config(base_settings.sources_config_path))
    filters = load_filters_config(base_settings.filters_config_path)
    return RuntimeConfig(
        version_id=version_id,
        settings=base_settings,
        sources=sources,
        filters=filters,
        prompts=default_prompts(),
        template=dict(DEFAULT_POST_TEMPLATE),
    )


def load_runtime_config(
    session_factory: sessionmaker[Session], base_settings: Settings | None = None
) -> RuntimeConfig:
    """Load the active DB config snapshot, falling back to DB rows/files/env."""
    base = base_settings or Settings()
    with session_factory() as session:
        repos = Repositories.for_session(session)
        version = repos.config_versions.get_active()
        if version is not None:
            return runtime_config_from_version(repos, version, base)
        # No version row yet (unseeded DB): overlay any DB settings/prompts that
        # do exist, and use current files for sources/filters/template.
        rows = repos.settings.values()
        settings = build_settings(base, rows) if rows else base
        sources = tuple(load_sources_config(settings.sources_config_path))
        filters = load_filters_config(settings.filters_config_path)
        prompts = default_prompts()
        for key in PROMPT_KEYS:
            row = repos.prompt_versions.get_active(key)
            if row is not None:
                prompts[key] = PromptConfig(key=key, version=row.version, content=row.content)
        return RuntimeConfig(
            version_id=None,
            settings=settings,
            sources=sources,
            filters=filters,
            prompts=prompts,
            template=dict(DEFAULT_POST_TEMPLATE),
        )


def resolve_item_template(
    repos: Repositories,
    item: Item,
    *,
    active_config: RuntimeConfig | None = None,
) -> Mapping[str, str]:
    """Post template from the item's pinned snapshot, else the active/default one."""
    if item.config_version_id is None:
        return active_config.template if active_config is not None else DEFAULT_POST_TEMPLATE
    if active_config is not None and active_config.version_id == item.config_version_id:
        return active_config.template
    version = repos.config_versions.get(item.config_version_id)
    if version is None or not isinstance(version.config, dict):
        return active_config.template if active_config is not None else DEFAULT_POST_TEMPLATE
    raw_template = version.config.get("template")
    template = dict(DEFAULT_POST_TEMPLATE)
    if isinstance(raw_template, dict):
        for key, value in raw_template.items():
            if isinstance(key, str) and isinstance(value, str):
                template[key] = value
    return template


def load_runtime_config_for_version(
    repos: Repositories,
    version_id: int,
    base_settings: Settings,
) -> RuntimeConfig | None:
    version = repos.config_versions.get(version_id)
    if version is None:
        return None
    return runtime_config_from_version(repos, version, base_settings)


def resolve_item_runtime_config(
    repos: Repositories,
    item: Item,
    *,
    base_settings: Settings | None = None,
    active_config: RuntimeConfig | None = None,
) -> RuntimeConfig | None:
    """Resolve the item's pinned snapshot; rows without one use stage defaults."""
    if item.config_version_id is None:
        return None
    if active_config is not None and active_config.version_id == item.config_version_id:
        return active_config
    base = base_settings or (active_config.settings if active_config is not None else Settings())
    return load_runtime_config_for_version(repos, item.config_version_id, base)
