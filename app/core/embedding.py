"""Embedding backends: Voyage AI (active default) or NVIDIA (kept behind the flag)."""

from __future__ import annotations

from enum import StrEnum


class EmbedProvider(StrEnum):
    VOYAGE = "voyage"
    NVIDIA = "nvidia"
