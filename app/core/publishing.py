"""Publishing modes: human approval (default) or automatic publishing."""

from __future__ import annotations

from enum import StrEnum


class PublishingMode(StrEnum):
    APPROVAL = "approval"
    AUTO = "auto"
