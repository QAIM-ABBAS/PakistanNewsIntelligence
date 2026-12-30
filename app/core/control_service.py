"""Shared pipeline pause/resume service with audit logging."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.controls import CONTROL_KEYS, ControlKey, is_effectively_paused, parse_control_key
from app.db.models import utcnow
from app.db.repositories import Repositories


@dataclass(frozen=True, slots=True)
class ControlState:
    key: str
    paused: bool
    updated_at: datetime | None
    updated_by: str | None


@dataclass(frozen=True, slots=True)
class ControlChange:
    key: str
    paused: bool
    changed: bool
    old_paused: bool
    updated_at: datetime
    updated_by: str


def collect_controls(session_factory: sessionmaker[Session]) -> tuple[ControlState, ...]:
    """Current state for every control key; missing rows mean not paused."""
    with session_factory() as session:
        rows = {
            row.name: row for row in Repositories.for_session(session).pipeline_controls.list_all()
        }
    states: list[ControlState] = []
    for key in CONTROL_KEYS:
        row = rows.get(key.value)
        states.append(
            ControlState(
                key=key.value,
                paused=bool(row.paused) if row is not None else False,
                updated_at=row.updated_at if row is not None else None,
                updated_by=row.updated_by if row is not None else None,
            )
        )
    return tuple(states)


def load_paused_controls(session_factory: sessionmaker[Session]) -> frozenset[str]:
    """Names of controls currently paused (missing rows are not paused)."""
    with session_factory() as session:
        return Repositories.for_session(session).pipeline_controls.paused_names()


def is_stage_paused(paused_names: Collection[str], key: ControlKey | str) -> bool:
    return is_effectively_paused(paused_names, str(key))


def set_control_paused(
    session_factory: sessionmaker[Session],
    key: ControlKey | str,
    paused: bool,
    *,
    actor: str,
    now: datetime | None = None,
    note: str | None = None,
) -> ControlChange:
    """Set one global/stage pause flag, validate, audit old/new and return the change."""
    control = parse_control_key(str(key))
    if not isinstance(paused, bool):
        raise ValueError("paused must be a boolean")
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        existing = repos.pipeline_controls.get(control.value)
        old_paused = bool(existing.paused) if existing is not None else False
        if old_paused == paused:
            return ControlChange(
                key=control.value,
                paused=paused,
                changed=False,
                old_paused=old_paused,
                updated_at=existing.updated_at if existing is not None else timestamp,
                updated_by=existing.updated_by if existing is not None else actor,
            )
        repos.pipeline_controls.set_paused(
            control.value,
            paused,
            updated_at=timestamp,
            updated_by=actor,
        )
        repos.audit_log.add(
            actor=actor,
            action="pipeline.paused" if paused else "pipeline.resumed",
            entity_type="pipeline_control",
            entity_id=control.value,
            old_value={control.value: old_paused},
            new_value={control.value: paused},
            details={"note": note} if note else None,
            created_at=timestamp,
        )
        return ControlChange(
            key=control.value,
            paused=paused,
            changed=True,
            old_paused=old_paused,
            updated_at=timestamp,
            updated_by=actor,
        )


def toggle_control_paused(
    session_factory: sessionmaker[Session],
    key: ControlKey | str,
    *,
    actor: str,
    now: datetime | None = None,
) -> ControlChange:
    """Flip one control flag inside a single transaction and audit it."""
    control = parse_control_key(str(key))
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        existing = repos.pipeline_controls.get(control.value)
        old_paused = bool(existing.paused) if existing is not None else False
        new_paused = not old_paused
        repos.pipeline_controls.set_paused(
            control.value,
            new_paused,
            updated_at=timestamp,
            updated_by=actor,
        )
        repos.audit_log.add(
            actor=actor,
            action="pipeline.paused" if new_paused else "pipeline.resumed",
            entity_type="pipeline_control",
            entity_id=control.value,
            old_value={control.value: old_paused},
            new_value={control.value: new_paused},
            created_at=timestamp,
        )
        return ControlChange(
            key=control.value,
            paused=new_paused,
            changed=True,
            old_paused=old_paused,
            updated_at=timestamp,
            updated_by=actor,
        )
