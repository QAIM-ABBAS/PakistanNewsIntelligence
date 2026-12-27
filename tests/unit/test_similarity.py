"""Unit tests for normalization, similarity, keyword matching and embedding validation."""

from __future__ import annotations

import math

import pytest

from app.pipeline.similarity import (
    contains_keyword,
    cosine_similarity,
    matches_any_keyword,
    normalize_text,
    prepare_keyword,
    title_similarity,
    tokenize,
    validate_embeddings,
)


def test_normalize_text_folds_persian_arabic_variants_and_zwnj() -> None:
    assert normalize_text("پاكستان و ايران") == normalize_text("پاکستان و ایران")
    assert normalize_text("اسلام‌آباد") == "اسلام آباد"
    assert normalize_text("  خبر، آزمایشی!  ") == "خبر آزمایشی"
    assert normalize_text("۱۲۳۴") == "1234"
    assert normalize_text("٠١٢٣") == "0123"
    assert normalize_text("مُحَمَّد") == "محمد"


def test_normalize_text_handles_english_case_and_punctuation() -> None:
    assert normalize_text("Pakistan's Economy: Up 5%!") == "pakistan s economy up 5"
    assert tokenize("نواز شریف") == ["نواز", "شریف"]


def test_title_similarity_token_dice() -> None:
    assert title_similarity("one two three", "one two three") == 1.0
    assert title_similarity("one two three", "one two four") == pytest.approx(2 / 3)
    assert title_similarity("", "one") == 0.0
    assert title_similarity("پاکستان و ایران", "ایران و پاکستان") == 1.0
    # Arabic/Persian character variants match after normalization.
    assert title_similarity("پاكستان توافق", "پاکستان توافق") == 1.0


def test_keyword_matching_is_token_based_and_normalized() -> None:
    keyword = prepare_keyword("پاکستان")
    assert contains_keyword("خبر پاکستان امروز", keyword)
    assert not contains_keyword("پاکستانی‌ها", keyword)
    assert contains_keyword("اخبار پاکستانی", prepare_keyword("پاکستانی"))
    assert contains_keyword("اسلام آباد", prepare_keyword("اسلام‌آباد"))
    assert contains_keyword("پاكستان", prepare_keyword("پاکستان"))
    phrase = prepare_keyword("khyber pakhtunkhwa")
    assert contains_keyword("news from Khyber Pakhtunkhwa today", phrase)
    assert not contains_keyword("news from khyber today pakhtunkhwa", phrase)


def test_matches_any_keyword_reads_title_and_body() -> None:
    keywords = [prepare_keyword("پاکستان"), prepare_keyword("اسلام‌آباد")]
    assert matches_any_keyword("خبر", "در اسلام آباد", keywords)
    assert matches_any_keyword("Islamabad news", None, [prepare_keyword("Islamabad")])
    assert not matches_any_keyword("خبر", "در لندن", keywords)


def test_prepare_keyword_rejects_punctuation_only() -> None:
    with pytest.raises(ValueError, match="keyword"):
        prepare_keyword("!!!")


def test_cosine_similarity_and_dimension_mismatch() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([1.0, 1.0], [-1.0, -1.0]) == pytest.approx(-1.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine_similarity([], []) == 0.0
    with pytest.raises(ValueError, match="dimension mismatch"):
        cosine_similarity([1.0], [1.0, 2.0])


def test_validate_embeddings_accepts_valid_and_rejects_bad_shapes() -> None:
    assert validate_embeddings([[1, 2.5]], 1) == [[1.0, 2.5]]
    assert validate_embeddings([], 0) == []
    with pytest.raises(ValueError, match="expected 2"):
        validate_embeddings([[1.0]], 2)
    with pytest.raises(ValueError, match="non-empty"):
        validate_embeddings([[]], 1)
    with pytest.raises(ValueError, match="same dimension"):
        validate_embeddings([[1.0], [1.0, 2.0]], 2)
    with pytest.raises(ValueError, match="numbers"):
        validate_embeddings([["x"]], 1)  # type: ignore[list-item]
    with pytest.raises(ValueError, match="numbers"):
        validate_embeddings([[True]], 1)
    with pytest.raises(ValueError, match="finite"):
        validate_embeddings([[math.nan]], 1)
    with pytest.raises(ValueError, match="finite"):
        validate_embeddings([[math.inf]], 1)
    with pytest.raises(ValueError, match="expected"):
        validate_embeddings("not a list", 1)
