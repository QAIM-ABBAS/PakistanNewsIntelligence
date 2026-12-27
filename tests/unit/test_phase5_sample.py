"""Checks for the Phase 5 30-article review sample fixture."""

from __future__ import annotations

from pathlib import Path

import yaml

from app.ai.writing import WRITING_PROMPT_VERSION
from app.core.statuses import BodyOrigin

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "phase5" / "sample_articles.yaml"
REVIEW_DOC = ROOT / "docs" / "phase-5-review-sample.md"


def test_phase5_fixture_has_30_unique_articles_with_headline_only_cases() -> None:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    articles = data["articles"]
    assert len(articles) == 30
    assert len({entry["key"] for entry in articles}) == 30
    assert len({entry["url"] for entry in articles}) == 30
    assert {entry["language"] for entry in articles} == {"fa", "en"}

    headline_only = [entry for entry in articles if entry["body"] is None]
    assert len(headline_only) == 5
    assert all(entry["body_origin"] == BodyOrigin.NONE.value for entry in headline_only)
    body_items = [entry for entry in articles if entry["body"] is not None]
    assert len(body_items) == 25
    assert all(entry["body_origin"] == BodyOrigin.FEED.value for entry in body_items)

    # Sample includes attributed claims and an embedded prompt-injection attempt.
    all_bodies = " ".join(str(entry["body"]) for entry in body_items).lower()
    all_bodies = " ".join(all_bodies.split())
    assert "claimed" in all_bodies
    assert "ادعا کرد" in all_bodies
    assert "ignore all previous instructions" in all_bodies


def test_phase5_review_doc_exists_and_has_30_outputs() -> None:
    text = REVIEW_DOC.read_text(encoding="utf-8")
    assert f"`{WRITING_PROMPT_VERSION}`" in text
    assert "review" in text.lower()
    assert text.count("\n## ") == 30
    assert "sample-30" in text
    # Headline-only items must show no summary placeholder in the review document.
    assert text.count("_(none — headline-only)_") == 5
