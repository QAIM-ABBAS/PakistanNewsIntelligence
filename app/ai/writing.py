"""Versioned Persian writing prompt and validated writing-response helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.ai.base import SummaryDraft

WRITING_PROMPT_VERSION = "writing-v1"
WRITING_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "writing_v1.txt"
MAX_TITLE_CHARS = 300
MAX_SUMMARY_CHARS = 1200


class SummaryValidationError(ValueError):
    """The AI returned writing content that is not valid Persian output."""


@dataclass(frozen=True, slots=True)
class WrittenContent:
    """Parsed and validated title/summary text from a writing response."""

    title: str
    summary: str | None


class _WritingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    summary: str | None = Field(max_length=MAX_SUMMARY_CHARS)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be blank")
        return cleaned

    @field_validator("summary")
    @classmethod
    def _clean_summary(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("summary must not be blank when present")
        return cleaned


def load_writing_prompt() -> str:
    return WRITING_PROMPT_PATH.read_text(encoding="utf-8")


def _strip_code_fence(raw: str) -> str:
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text


def parse_writing_response(raw: str) -> WrittenContent:
    """Parse and validate the AI's title/summary JSON response."""
    if not isinstance(raw, str) or not raw.strip():
        raise SummaryValidationError("writing response is empty")
    payload = _strip_code_fence(raw)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise SummaryValidationError(f"writing response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SummaryValidationError("writing response must be a JSON object")
    try:
        parsed = _WritingOutput.model_validate(data)
    except ValidationError as exc:
        raise SummaryValidationError(f"writing response failed validation: {exc}") from exc
    return WrittenContent(title=parsed.title, summary=parsed.summary)


def validate_summary_draft(draft: SummaryDraft, *, headline_only: bool) -> SummaryDraft:
    """Check a provider draft and enforce the no-summary rule for headline-only items."""
    if not isinstance(draft, SummaryDraft):
        raise SummaryValidationError("writing provider did not return a SummaryDraft")
    title = " ".join(draft.title.split()) if isinstance(draft.title, str) else ""
    if not title or len(title) > MAX_TITLE_CHARS:
        raise SummaryValidationError(
            f"writing title must be 1-{MAX_TITLE_CHARS} non-blank characters"
        )
    if not draft.model.strip() or not draft.prompt_version.strip():
        raise SummaryValidationError("writing draft is missing model or prompt version")
    for name, value in (("tokens_in", draft.tokens_in), ("tokens_out", draft.tokens_out)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SummaryValidationError(f"{name} must be a non-negative integer")

    summary: str | None = None
    if not headline_only:
        if not isinstance(draft.summary, str):
            raise SummaryValidationError("summary is required when the article has a body")
        summary = " ".join(draft.summary.split())
        if not summary or len(summary) > MAX_SUMMARY_CHARS:
            raise SummaryValidationError(
                f"writing summary must be 1-{MAX_SUMMARY_CHARS} non-blank characters"
            )
    return SummaryDraft(
        title=title,
        summary=summary,
        model=draft.model.strip(),
        prompt_version=draft.prompt_version.strip(),
        tokens_in=draft.tokens_in,
        tokens_out=draft.tokens_out,
    )
