"""Versioned scoring prompt and validated JSON scoring response."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ai.base import ScoreDraft
from app.core.categories import Category

SCORING_PROMPT_VERSION = "scoring-v1"
SCORING_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "scoring_v1.txt"


class ScoreValidationError(ValueError):
    """The AI returned a scoring response that is not valid schema JSON."""


class _ScoreOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relevance: int = Field(strict=True, ge=1, le=5)
    importance: int = Field(strict=True, ge=1, le=5)
    category: Category


def load_scoring_prompt() -> str:
    return SCORING_PROMPT_PATH.read_text(encoding="utf-8")


def _strip_code_fence(raw: str) -> str:
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text


def parse_score_response(raw: str) -> ScoreDraft:
    """Parse and validate the AI's JSON scoring response."""
    if not isinstance(raw, str) or not raw.strip():
        raise ScoreValidationError("scoring response is empty")
    payload = _strip_code_fence(raw)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ScoreValidationError(f"scoring response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ScoreValidationError("scoring response must be a JSON object")
    try:
        parsed = _ScoreOutput.model_validate(data)
    except ValidationError as exc:
        raise ScoreValidationError(f"scoring response failed validation: {exc}") from exc
    return ScoreDraft(
        relevance=parsed.relevance,
        importance=parsed.importance,
        category=parsed.category,
    )
