"""Standalone live check for the Voyage embeddings endpoint (reads `.env`)."""

from __future__ import annotations

import math
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
TEXTS = [
    "How do I reset my password?",
    "I forgot my login credentials",
    "Best pizza recipe",
]


def _read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _cosine(left: list[float], right: list[float]) -> float:
    dot = math.fsum(a * b for a, b in zip(left, right, strict=True))
    norm_l = math.sqrt(math.fsum(a * a for a in left))
    norm_r = math.sqrt(math.fsum(b * b for b in right))
    return dot / (norm_l * norm_r) if norm_l and norm_r else 0.0


def _unknown_model(status: int, body: str) -> bool:
    if status == 404:
        return True
    if status != 400:
        return False
    lowered = body.lower()
    return "model" in lowered and any(
        marker in lowered
        for marker in (
            "not found",
            "unknown",
            "invalid",
            "does not exist",
            "not exist",
            "no such",
            "not available",
            "unsupported",
            "not supported",
        )
    )


def main() -> int:
    env = _read_env()
    api_key = env.get("VOYAGE_API_KEY", "").strip()
    if not api_key:
        print("ERROR: VOYAGE_API_KEY is missing from .env")
        return 1
    base_url = (env.get("VOYAGE_BASE_URL") or "https://api.voyageai.com/v1").rstrip("/")
    models = [
        env.get("VOYAGE_EMBEDDING_MODEL") or "voyage-3.5-lite",
        env.get("VOYAGE_EMBEDDING_MODEL_FALLBACK") or "voyage-3-lite",
    ]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    resolved: str | None = None
    response: httpx.Response | None = None
    try:
        with httpx.Client(timeout=60.0) as client:
            for index, model in enumerate(dict.fromkeys(models)):
                response = client.post(
                    f"{base_url}/embeddings",
                    headers=headers,
                    json={"model": model, "input": TEXTS, "input_type": "document"},
                )
                print(f"model={model} status={response.status_code}")
                if response.status_code == 200:
                    resolved = model
                    break
                body = response.text.replace(api_key, "<redacted>")
                print(f"body={body[:500].replace(chr(10), ' ')}")
                if index == 0 and _unknown_model(response.status_code, response.text):
                    print("primary model unavailable; trying fallback")
                    continue
                return 2
    except Exception as exc:
        print(f"request failed: {type(exc).__name__}: {str(exc).replace(api_key, '<redacted>')}")
        return 2

    if response is None or resolved is None:
        print("no successful Voyage response")
        return 2
    data = response.json()
    entries = sorted(data.get("data", []), key=lambda entry: entry["index"])
    vectors = [entry["embedding"] for entry in entries]
    if len(vectors) != len(TEXTS):
        print(f"unexpected vector count: {len(vectors)}")
        return 2
    dims = {len(vector) for vector in vectors}
    print(f"provider_tag=voyage:{resolved}")
    print(f"resolved_model={resolved}")
    print(f"dimension={vectors[0] and len(vectors[0])} dims={sorted(dims)}")
    print(f"cosine(a,b)={_cosine(vectors[0], vectors[1]):.6f}")
    print(f"cosine(a,c)={_cosine(vectors[0], vectors[2]):.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
