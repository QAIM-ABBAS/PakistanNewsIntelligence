"""Allowed output/category labels for relevance scoring (owner-approved categories)."""

from __future__ import annotations

from enum import StrEnum


class Category(StrEnum):
    POLITICS = "politics"
    SECURITY = "security"
    ECONOMY = "economy"
    FOREIGN_RELATIONS = "foreign_relations"
