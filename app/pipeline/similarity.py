"""Text normalization and similarity helpers used by dedupe and selection."""

from __future__ import annotations

import math
import numbers
import unicodedata
from collections import Counter
from collections.abc import Sequence

_PERSIAN_TRANSLATION = str.maketrans(
    {
        "ي": "ی",  # Arabic yeh -> Persian yeh
        "ى": "ی",
        "ك": "ک",  # Arabic kaf -> Persian kaf
        "ة": "ه",
        "ۀ": "ه",
        "ؤ": "و",
        "إ": "ا",
        "أ": "ا",
    }
)
_DIACRITICS = frozenset(
    {chr(code) for code in range(0x064B, 0x0660)}
    | {"\u0670", "\u06d6", "\u06d7", "\u06d8", "\u06d9", "\u06da", "\u06db", "\u06dc"}
)
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_text(text: str) -> str:
    """Fold Persian/Arabic variants, punctuation and whitespace for matching."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_PERSIAN_TRANSLATION)
    # ZWNJ and other zero-width joiners become spaces so "اسلام‌آباد" == "اسلام آباد".
    folded = folded.replace("\u200c", " ").replace("\u200d", " ").replace("\ufeff", " ")
    chars: list[str] = []
    for char in folded:
        if char in _DIACRITICS or char == "\u0640":
            continue
        if char.isalnum():
            chars.append(char)
        else:
            chars.append(" ")
    return " ".join("".join(chars).translate(_DIGITS).split())


def tokenize(text: str) -> list[str]:
    normalized = normalize_text(text)
    return normalized.split() if normalized else []


def title_similarity(left: str, right: str) -> float:
    """Multiset token Dice similarity (0.0 to 1.0) over normalized titles."""
    left_tokens = tokenize(left)
    right_tokens = tokenize(right)
    if not left_tokens or not right_tokens:
        return 0.0
    left_counts = Counter(left_tokens)
    right_counts = Counter(right_tokens)
    shared = sum((left_counts & right_counts).values())
    if shared == 0:
        return 0.0
    return (2.0 * shared) / (len(left_tokens) + len(right_tokens))


def prepare_keyword(keyword: str) -> tuple[str, ...]:
    """Normalize a keyword phrase into tokens for token-subsequence matching."""
    tokens = tuple(tokenize(keyword))
    if not tokens:
        raise ValueError(f"keyword must contain at least one letter or digit: {keyword!r}")
    return tokens


def contains_keyword(text: str, keyword_tokens: Sequence[str]) -> bool:
    """True when the normalized keyword tokens appear contiguously in `text`."""
    tokens = tokenize(text)
    wanted = len(keyword_tokens)
    if wanted == 0 or wanted > len(tokens):
        return False
    first = keyword_tokens[0]
    for index in range(len(tokens) - wanted + 1):
        if tokens[index] == first and tuple(tokens[index : index + wanted]) == tuple(
            keyword_tokens
        ):
            return True
    return False


def matches_any_keyword(title: str, body: str | None, keywords: Sequence[Sequence[str]]) -> bool:
    """Keyword pre-filter over the title and body combined."""
    text = f"{title}\n{body or ''}"
    return any(contains_keyword(text, keyword) for keyword in keywords)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity; returns 0.0 for zero-length/zero vectors."""
    if len(left) != len(right):
        raise ValueError(f"embedding dimension mismatch: {len(left)} != {len(right)}")
    if not left:
        return 0.0
    dot = math.fsum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(math.fsum(a * a for a in left))
    right_norm = math.sqrt(math.fsum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def validate_embeddings(vectors: object, expected_count: int) -> list[list[float]]:
    """Validate a provider embedding response: count, non-empty and finite numbers."""
    if not isinstance(vectors, (list, tuple)) or len(vectors) != expected_count:
        raise ValueError(f"expected {expected_count} embeddings")
    result: list[list[float]] = []
    dimension: int | None = None
    for vector in vectors:
        if not isinstance(vector, (list, tuple)) or not vector:
            raise ValueError("embedding vectors must be non-empty lists of numbers")
        if dimension is None:
            dimension = len(vector)
        elif len(vector) != dimension:
            raise ValueError("embedding vectors must all have the same dimension")
        numeric: list[float] = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, numbers.Real):
                raise ValueError("embedding values must be numbers")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("embedding values must be finite")
            numeric.append(number)
        result.append(numeric)
    return result
