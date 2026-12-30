"""Operational pause/resume control keys (global and per pipeline stage)."""

from __future__ import annotations

from collections.abc import Collection
from enum import StrEnum


class ControlKey(StrEnum):
    GLOBAL = "global"
    FETCH = "fetch"
    EXTRACT = "extract"
    DEDUPE = "dedupe"
    SELECT = "select"
    WRITE = "write"
    SUBMIT = "submit"
    NOTIFY = "notify"
    SEND = "send"


CONTROL_KEYS: tuple[ControlKey, ...] = tuple(ControlKey)
STAGE_CONTROL_KEYS: tuple[ControlKey, ...] = tuple(
    key for key in CONTROL_KEYS if key is not ControlKey.GLOBAL
)


def parse_control_key(value: str) -> ControlKey:
    cleaned = value.strip().lower()
    try:
        return ControlKey(cleaned)
    except ValueError:
        raise ValueError(f"unknown pipeline control: {value!r}") from None


def is_effectively_paused(paused_names: Collection[str], key: str) -> bool:
    """A stage is paused when it is paused itself or the global pause is on."""
    try:
        stage = parse_control_key(key)
    except ValueError:
        return ControlKey.GLOBAL.value in paused_names
    return (
        ControlKey.GLOBAL.value in paused_names
        or stage.value in paused_names
        or ControlKey.GLOBAL in paused_names  # tolerate enum collections in tests
        or stage in paused_names
    )
