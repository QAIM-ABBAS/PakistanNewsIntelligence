"""Deterministic test-only concept embeddings for the Phase 4 labelled set.

The production provider uses NVIDIA multilingual embeddings. They were not
reachable reliably from the owner's account during Phase 4 (DEGRADED/timeout),
so the offline evaluation uses a tiny bilingual concept lexicon instead. It
still exercises the real cosine-similarity/threshold code in DedupeStage.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from app.pipeline.similarity import tokenize

ROOT = Path(__file__).resolve().parents[1]
PHASE4_FIXTURE = ROOT / "tests" / "fixtures" / "phase4" / "labelled_set.yaml"


def load_labelled_set() -> dict:
    return yaml.safe_load(PHASE4_FIXTURE.read_text(encoding="utf-8"))


_CONCEPTS: tuple[str, ...] = (
    "pakistan",
    "iran",
    "trade",
    "agreement",
    "sign",
    "islamabad",
    "minister",
    "country",
    "army",
    "security",
    "operation",
    "balochistan",
    "border",
    "force",
    "region",
    "launch",
    "price",
    "oil",
    "fuel",
    "increase",
    "energy",
    "ministry",
    "announce",
    "parliament",
    "budget",
    "tax",
    "police",
    "arrest",
    "bombing",
    "investment",
    "fund",
    "karachi",
)
_INDEX = {concept: index for index, concept in enumerate(_CONCEPTS)}
HASH_BUCKETS = 16
DIMENSION = len(_CONCEPTS) + HASH_BUCKETS

_TOKEN_CONCEPTS: dict[str, str] = {
    # Shared country/place names.
    "pakistan": "pakistan",
    "pakistani": "pakistan",
    "پاکستان": "pakistan",
    "پاکستانی": "pakistan",
    "iran": "iran",
    "ایران": "iran",
    "islamabad": "islamabad",
    "اسلام": "islamabad",
    "آباد": "islamabad",
    "karachi": "karachi",
    "کراچی": "karachi",
    "balochistan": "balochistan",
    "بلوچستان": "balochistan",
    # Trade / diplomacy.
    "trade": "trade",
    "commercial": "trade",
    "تجاری": "trade",
    "تجارت": "trade",
    "agreement": "agreement",
    "pact": "agreement",
    "deal": "agreement",
    "توافق": "agreement",
    "توافقنامه": "agreement",
    "sign": "sign",
    "signed": "sign",
    "seal": "sign",
    "sealed": "sign",
    "امضا": "sign",
    "minister": "minister",
    "ministers": "minister",
    "وزیر": "minister",
    "وزیران": "minister",
    "country": "country",
    "countries": "country",
    "کشور": "country",
    "کشورهای": "country",
    # Security.
    "army": "army",
    "military": "army",
    "ارتش": "army",
    "نظامی": "army",
    "security": "security",
    "امنیتی": "security",
    "operation": "operation",
    "operations": "operation",
    "عملیات": "operation",
    "border": "border",
    "مرزی": "border",
    "force": "force",
    "forces": "force",
    "نیروهای": "force",
    "region": "region",
    "منطقه": "region",
    "launch": "launch",
    "launches": "launch",
    "began": "launch",
    "آغاز": "launch",
    # Economy.
    "price": "price",
    "prices": "price",
    "قیمت": "price",
    "oil": "oil",
    "نفت": "oil",
    "fuel": "fuel",
    "سوخت": "fuel",
    "increase": "increase",
    "higher": "increase",
    "climb": "increase",
    "افزایش": "increase",
    "یافت": "increase",
    "energy": "energy",
    "انرژی": "energy",
    "ministry": "ministry",
    "وزارت": "ministry",
    "announce": "announce",
    "announced": "announce",
    "خبر": "announce",
    "داد": "announce",
    # Domestic / control topics.
    "parliament": "parliament",
    "مجلس": "parliament",
    "پارلمان": "parliament",
    "budget": "budget",
    "بودجه": "budget",
    "tax": "tax",
    "taxes": "tax",
    "مالیات": "tax",
    "police": "police",
    "پلیس": "police",
    "arrest": "arrest",
    "arrested": "arrest",
    "بازداشت": "arrest",
    "bombing": "bombing",
    "انفجار": "bombing",
    "investment": "investment",
    "سرمایه": "investment",
    "fund": "fund",
    "صندوق": "fund",
}


def concept_embedding(text: str) -> list[float]:
    tokens = tokenize(text)
    vector = [0.0] * DIMENSION
    for token in tokens:
        concept = _TOKEN_CONCEPTS.get(token)
        if concept is not None:
            vector[_INDEX[concept]] += 1.0
    if any(vector):
        return vector
    # No known concept tokens: hash tokens into separate fallback buckets so
    # unrelated texts do not collapse onto the same vector.
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        vector[len(_CONCEPTS) + int.from_bytes(digest[:4], "big") % HASH_BUCKETS] += 1.0
    if not any(vector):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        vector[len(_CONCEPTS) + int.from_bytes(digest[:4], "big") % HASH_BUCKETS] = 1.0
    return vector
