"""Validated, versioned, audited and reversible config changes.

Runtime readers use `app.core.runtime_config`; this module owns writes: the
one-time idempotent seed from files/env, settings/prompt/source/filter/template
updates, config rollback and process heartbeats.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.filters import FiltersConfig, load_filters_config
from app.core.runtime_config import (
    DEFAULT_PROMPT_FILES,
    EDITABLE_SETTING_FIELDS,
    PROMPT_KEYS,
    PromptConfig,
    RuntimeConfig,
    build_settings,
    default_prompts,
    parse_prompt_refs,
    runtime_config_from_version,
    settings_to_snapshot,
    snapshot_from_runtime,
)
from app.core.settings import Settings
from app.db.models import ConfigVersion, PromptVersion, utcnow
from app.db.repositories import Repositories
from app.publishing.templates import DEFAULT_POST_TEMPLATE
from app.sources.config import SourceConfig, SourcesFile, load_sources_config

SEED_ACTOR = "seed"
_PROMPT_VERSION_RE = re.compile(r"^(.+)-v(\d+)$")


def _snapshot_prompts(runtime: RuntimeConfig) -> dict[str, dict[str, str]]:
    return {key: {"version": prompt.version} for key, prompt in runtime.prompts.items()}


def _snapshot_for_repos(
    repos: Repositories, base_settings: Settings
) -> tuple[dict[str, object], RuntimeConfig]:
    """Current config snapshot + runtime, falling back to files when unseeded."""
    active = repos.config_versions.get_active()
    if active is not None:
        runtime = runtime_config_from_version(repos, active, base_settings)
        return copy.deepcopy(active.config), runtime
    rows = repos.settings.values()
    settings = build_settings(base_settings, rows)
    sources = tuple(load_sources_config(base_settings.sources_config_path))
    filters = load_filters_config(base_settings.filters_config_path)
    prompts: dict[str, PromptConfig] = {}
    for key in PROMPT_KEYS:
        row = repos.prompt_versions.get_active(key)
        if row is not None:
            prompts[key] = PromptConfig(key=key, version=row.version, content=row.content)
        else:
            prompts[key] = default_prompts()[key]
    runtime = RuntimeConfig(
        version_id=None,
        settings=settings,
        sources=sources,
        filters=filters,
        prompts=prompts,
        template=dict(DEFAULT_POST_TEMPLATE),
    )
    return snapshot_from_runtime(runtime), runtime


def _audit(
    repos: Repositories,
    *,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str | None,
    old_value: object | None,
    new_value: object | None,
    details: object | None = None,
    at: datetime | None = None,
) -> None:
    repos.audit_log.add(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        old_value=old_value,
        new_value=new_value,
        details=details,
        created_at=at or utcnow(),
    )


def seed_config(
    session_factory: sessionmaker[Session],
    base_settings: Settings | None = None,
    *,
    actor: str = SEED_ACTOR,
) -> ConfigVersion | None:
    """Idempotently seed settings, prompts, admins and initial config snapshot.

    Existing DB values are never overwritten, so edits made in the database stay
    the source of truth after the first seed.
    """
    settings = base_settings or Settings()
    now = utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        # 1. Settings: insert missing editable keys only.
        existing_settings = repos.settings.values()
        for key, value in settings_to_snapshot(settings).items():
            if key not in existing_settings:
                repos.settings.upsert(key, value, updated_by=actor, updated_at=now)

        # 2. Prompts: seed missing prompt keys only.
        seeded_prompts: dict[str, PromptConfig] = {}
        for key, (version, path) in DEFAULT_PROMPT_FILES.items():
            rows = repos.prompt_versions.list_for_key(key)
            if not rows:
                content = path.read_text(encoding="utf-8")
                repos.prompt_versions.create(
                    prompt_key=key,
                    version=version,
                    content=content,
                    is_active=True,
                    created_by=actor,
                    created_at=now,
                    note="seeded from file",
                )
                rows = repos.prompt_versions.list_for_key(key)
            active = next((row for row in rows if row.is_active), None)
            if active is None:
                active = repos.prompt_versions.set_active(key, rows[-1].version)
            seeded_prompts[key] = PromptConfig(
                key=key, version=active.version, content=active.content
            )

        # 3. Admins: owner IDs come from .env (fallback to approver IDs);
        # other approver IDs get the approver role. Existing rows are untouched.
        owner_ids = list(settings.telegram_owner_ids) or list(settings.telegram_approver_ids)
        for user_id in owner_ids:
            if repos.admins.get(user_id) is None:
                repos.admins.ensure_role(user_id, "owner", created_by=actor, created_at=now)
        owner_set = set(owner_ids)
        for user_id in settings.telegram_approver_ids:
            if user_id not in owner_set and repos.admins.get(user_id) is None:
                repos.admins.ensure_role(user_id, "approver", created_by=actor, created_at=now)

        # 4. Initial config snapshot only when none exists (one-time seed).
        existing_versions = repos.config_versions.count()
        if existing_versions > 0:
            return None
        current_rows = repos.settings.values()
        effective_settings = build_settings(settings, current_rows)
        sources = tuple(load_sources_config(settings.sources_config_path))
        filters = load_filters_config(settings.filters_config_path)
        runtime = RuntimeConfig(
            version_id=None,
            settings=effective_settings,
            sources=sources,
            filters=filters,
            prompts=seeded_prompts,
            template=dict(DEFAULT_POST_TEMPLATE),
        )
        snapshot = snapshot_from_runtime(runtime)
        version = repos.config_versions.create_active(
            config=snapshot,
            created_by=actor,
            created_at=now,
            note="seeded from files and environment",
        )
        _audit(
            repos,
            actor=actor,
            action="config.seeded",
            entity_type="config_version",
            entity_id=str(version.id),
            old_value=None,
            new_value=snapshot,
            at=now,
        )
        return version


def _create_version(
    repos: Repositories,
    snapshot: dict[str, object],
    *,
    actor: str,
    note: str | None,
    at: datetime,
    reverted_from_id: int | None = None,
) -> ConfigVersion:
    return repos.config_versions.create_active(
        config=snapshot,
        created_by=actor,
        created_at=at,
        note=note,
        reverted_from_id=reverted_from_id,
    )


def set_setting(
    session_factory: sessionmaker[Session],
    key: str,
    value: object,
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> ConfigVersion:
    """Validate and apply one editable setting, versioning and auditing it."""
    env_key = key.strip().upper()
    if env_key not in EDITABLE_SETTING_FIELDS:
        raise ValueError(f"setting {key!r} is not editable")
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        snapshot, runtime = _snapshot_for_repos(repos, base)
        old_settings = settings_to_snapshot(runtime.settings)
        overrides = dict(old_settings)
        overrides[env_key] = value
        validated = build_settings(base, overrides)
        new_settings = settings_to_snapshot(validated)
        new_value = new_settings[env_key]
        old_value = old_settings.get(env_key)
        now = utcnow()
        repos.settings.upsert(env_key, new_value, updated_by=actor, updated_at=now)
        snapshot["settings"] = new_settings
        version = _create_version(
            repos, snapshot, actor=actor, note=note or f"{env_key} updated", at=now
        )
        _audit(
            repos,
            actor=actor,
            action="setting.updated",
            entity_type="setting",
            entity_id=env_key,
            old_value={env_key: old_value},
            new_value={env_key: new_value},
            details={"config_version_id": version.id},
            at=now,
        )
        return version


def set_sources(
    session_factory: sessionmaker[Session],
    sources: Sequence[SourceConfig] | Sequence[Mapping[str, object]],
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> ConfigVersion:
    """Validate and replace the configured source list in a new snapshot."""
    raw = [
        source.model_dump(mode="json") if isinstance(source, SourceConfig) else dict(source)
        for source in sources
    ]
    validated = SourcesFile.model_validate({"sources": raw})
    new_sources = [source.model_dump(mode="json") for source in validated.sources]
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        snapshot, runtime = _snapshot_for_repos(repos, base)
        old_sources = snapshot.get("sources")
        snapshot["sources"] = new_sources
        now = utcnow()
        version = _create_version(
            repos, snapshot, actor=actor, note=note or "sources updated", at=now
        )
        _audit(
            repos,
            actor=actor,
            action="sources.updated",
            entity_type="sources",
            entity_id=None,
            old_value={"sources": old_sources, "config_version_id": runtime.version_id},
            new_value={"sources": new_sources, "config_version_id": version.id},
            at=now,
        )
        return version


def set_filters(
    session_factory: sessionmaker[Session],
    filters: FiltersConfig | Mapping[str, object],
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> ConfigVersion:
    """Validate and replace keywords/dedupe/selection filters in a new snapshot."""
    validated = (
        filters if isinstance(filters, FiltersConfig) else FiltersConfig.model_validate(filters)
    )
    new_filters = validated.model_dump(mode="json")
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        snapshot, runtime = _snapshot_for_repos(repos, base)
        old_filters = snapshot.get("filters")
        snapshot["filters"] = new_filters
        now = utcnow()
        version = _create_version(
            repos, snapshot, actor=actor, note=note or "filters updated", at=now
        )
        _audit(
            repos,
            actor=actor,
            action="filters.updated",
            entity_type="filters",
            entity_id=None,
            old_value={"filters": old_filters, "config_version_id": runtime.version_id},
            new_value={"filters": new_filters, "config_version_id": version.id},
            at=now,
        )
        return version


def set_template(
    session_factory: sessionmaker[Session],
    template: Mapping[str, str],
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> ConfigVersion:
    """Validate and replace post message template labels in a new snapshot."""
    merged = dict(DEFAULT_POST_TEMPLATE)
    for key, value in template.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            raise ValueError("template labels must be non-empty strings")
        merged[key] = value.strip()
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        snapshot, runtime = _snapshot_for_repos(repos, base)
        old_template = snapshot.get("template", dict(DEFAULT_POST_TEMPLATE))
        snapshot["template"] = merged
        now = utcnow()
        version = _create_version(
            repos, snapshot, actor=actor, note=note or "message template updated", at=now
        )
        _audit(
            repos,
            actor=actor,
            action="template.updated",
            entity_type="template",
            entity_id=None,
            old_value={"template": old_template, "config_version_id": runtime.version_id},
            new_value={"template": merged, "config_version_id": version.id},
            at=now,
        )
        return version


def _next_prompt_version(repos: Repositories, prompt_key: str) -> str:
    highest = 0
    for row in repos.prompt_versions.list_for_key(prompt_key):
        match = _PROMPT_VERSION_RE.match(row.version)
        if match and match.group(1) == prompt_key:
            highest = max(highest, int(match.group(2)))
    return f"{prompt_key}-v{highest + 1}"


def set_prompt(
    session_factory: sessionmaker[Session],
    prompt_key: str,
    content: str,
    *,
    actor: str,
    version: str | None = None,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> PromptVersion:
    """Create a new prompt version, activate it and snapshot it in a config version."""
    key = prompt_key.strip().lower()
    if key not in PROMPT_KEYS:
        raise ValueError(f"unknown prompt key: {prompt_key!r}")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("prompt content must not be empty")
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        active = repos.prompt_versions.get_active(key)
        old_version = active.version if active is not None else None
        version_name = (version or "").strip() or _next_prompt_version(repos, key)
        if repos.prompt_versions.get(key, version_name) is not None:
            raise ValueError(f"prompt {key!r} version {version_name!r} already exists")
        snapshot, runtime = _snapshot_for_repos(repos, base)
        now = utcnow()
        row = repos.prompt_versions.create(
            prompt_key=key,
            version=version_name,
            content=content,
            is_active=True,
            created_by=actor,
            created_at=now,
            note=note,
        )
        refs = parse_prompt_refs(snapshot.get("prompts", {}))
        refs[key] = {"version": version_name}
        snapshot["prompts"] = refs
        new_config = _create_version(
            repos,
            snapshot,
            actor=actor,
            note=note or f"prompt {key} activated {version_name}",
            at=now,
        )
        _audit(
            repos,
            actor=actor,
            action="prompt.created",
            entity_type="prompt",
            entity_id=f"{key}:{version_name}",
            old_value={"prompt_key": key, "version": old_version},
            new_value={"prompt_key": key, "version": version_name},
            details={
                "config_version_id": new_config.id,
                "previous_config_version_id": runtime.version_id,
                "prompt_version_id": row.id,
            },
            at=now,
        )
        return row


def activate_prompt_version(
    session_factory: sessionmaker[Session],
    prompt_key: str,
    version: str,
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> PromptVersion:
    """Roll back/forward to an existing prompt version and snapshot it."""
    key = prompt_key.strip().lower()
    if key not in PROMPT_KEYS:
        raise ValueError(f"unknown prompt key: {prompt_key!r}")
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        target = repos.prompt_versions.get(key, version)
        if target is None:
            raise LookupError(f"prompt {key!r} version {version!r} not found")
        snapshot, runtime = _snapshot_for_repos(repos, base)
        active = repos.prompt_versions.get_active(key)
        old_version = active.version if active is not None else None
        now = utcnow()
        repos.prompt_versions.set_active(key, version)
        refs = parse_prompt_refs(snapshot.get("prompts", {}))
        refs[key] = {"version": version}
        snapshot["prompts"] = refs
        new_config = _create_version(
            repos,
            snapshot,
            actor=actor,
            note=note or f"prompt {key} activated {version}",
            at=now,
        )
        _audit(
            repos,
            actor=actor,
            action="prompt.activated",
            entity_type="prompt",
            entity_id=f"{key}:{version}",
            old_value={"prompt_key": key, "version": old_version},
            new_value={"prompt_key": key, "version": version},
            details={
                "config_version_id": new_config.id,
                "previous_config_version_id": runtime.version_id,
            },
            at=now,
        )
        return target


def revert_config_version(
    session_factory: sessionmaker[Session],
    version_id: int,
    *,
    actor: str,
    note: str | None = None,
    base_settings: Settings | None = None,
) -> ConfigVersion:
    """Re-activate an older snapshot as a new version (history stays intact)."""
    base = base_settings or Settings()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        target = repos.config_versions.get(version_id)
        if target is None:
            raise LookupError(f"config version {version_id} not found")
        # Validate the target snapshot and that referenced prompt rows exist.
        runtime_config_from_version(repos, target, base)
        current = repos.config_versions.get_active()
        old_version_id = current.id if current is not None else None
        snapshot = copy.deepcopy(target.config)
        now = utcnow()
        settings_values = snapshot.get("settings", {})
        if isinstance(settings_values, dict):
            validated = build_settings(base, settings_values)
            canonical = settings_to_snapshot(validated)
            snapshot["settings"] = canonical
            for key, value in canonical.items():
                repos.settings.upsert(key, value, updated_by=actor, updated_at=now)
        prompt_refs = snapshot.get("prompts")
        if isinstance(prompt_refs, dict):
            for key, ref in parse_prompt_refs(prompt_refs).items():
                if repos.prompt_versions.get(key, ref["version"]) is None:
                    raise LookupError(f"prompt {key!r} version {ref['version']!r} not found")
                repos.prompt_versions.set_active(key, ref["version"])
        new_version = _create_version(
            repos,
            snapshot,
            actor=actor,
            note=note or f"reverted to config version {version_id}",
            at=now,
            reverted_from_id=version_id,
        )
        _audit(
            repos,
            actor=actor,
            action="config.reverted",
            entity_type="config_version",
            entity_id=str(new_version.id),
            old_value={"config_version_id": old_version_id},
            new_value={"config_version_id": new_version.id, "reverted_from_id": version_id},
            at=now,
        )
        return new_version


def start_process_heartbeat(
    session_factory: sessionmaker[Session],
    process: str,
    *,
    at: datetime | None = None,
) -> None:
    with session_factory() as session, session.begin():
        Repositories.for_session(session).process_heartbeats.start(process, at=at)


def record_process_heartbeat(
    session_factory: sessionmaker[Session],
    process: str,
    *,
    at: datetime | None = None,
    status: str = "running",
    error: str | None = None,
) -> None:
    with session_factory() as session, session.begin():
        Repositories.for_session(session).process_heartbeats.record(
            process,
            at=at,
            cycle=True,
            status=status,
            error=error,
        )
