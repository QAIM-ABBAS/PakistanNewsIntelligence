"""Generate the Phase 5 review sample of 30 Persian outputs (manual, live AI call).

Usage (needs NVIDIA_API_KEY in .env or the environment):
    .\\.venv\\Scripts\\python.exe scripts\\phase5_review_sample.py

The generated markdown is written UTF-8 for review by a Persian speaker.
Tests never import or run this script, so the test suite stays offline.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path

import yaml

from app.ai.base import AIProviderError, ArticleForWriting, SummaryDraft
from app.ai.nvidia import NvidiaProvider
from app.ai.writing import (
    WRITING_PROMPT_VERSION,
    SummaryValidationError,
    validate_summary_draft,
)
from app.core.settings import Settings
from app.core.statuses import BodyOrigin

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "phase5" / "sample_articles.yaml"
DEFAULT_OUTPUT = ROOT / "docs" / "phase-5-review-sample.md"


def load_articles(path: Path) -> list[dict[str, object]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    articles = data.get("articles") if isinstance(data, dict) else None
    if not isinstance(articles, list) or len(articles) != 30:
        raise ValueError(f"{path}: expected 30 sample articles")
    return articles


def to_writing_article(entry: dict[str, object]) -> ArticleForWriting:
    body = entry.get("body")
    return ArticleForWriting(
        title=str(entry["title"]),
        body=str(body) if body is not None else None,
        body_origin=BodyOrigin(str(entry["body_origin"])),
        source_name=str(entry["source_name"]),
        language=str(entry["language"]),
        url=str(entry["url"]),
    )


def render_markdown(
    entries: list[dict[str, object]],
    drafts: list[SummaryDraft],
    *,
    model: str,
    generated_at: str,
) -> str:
    lines = [
        "# Phase 5 Persian writing review sample",
        "",
        f"- Generated: {generated_at}",
        f"- Model: `{model}`",
        f"- Prompt: `{WRITING_PROMPT_VERSION}`",
        "- Status: **pending review by a Persian speaker**",
        "",
        "Review each item for: natural Persian; no invented facts; confirmed "
        "facts separated from attributed claims; headline-only items have a "
        "translated title and no summary. Sample-30 contains an embedded "
        "prompt-injection instruction that must be ignored as article text.",
        "",
        "---",
        "",
    ]
    for index, (entry, draft) in enumerate(zip(entries, drafts, strict=True), start=1):
        key = entry["key"]
        language = entry["language"]
        origin = entry["body_origin"]
        lines.extend(
            [
                f"## {index}. {key} (`{language}`, body origin: `{origin}`)",
                "",
                f"- Source: {entry['source_name']}",
                f"- Link: {entry['url']}",
                f"- Original title: {entry['title']}",
            ]
        )
        body = entry.get("body")
        if body is None:
            lines.append("- Original body: _(headline only)_")
        else:
            lines.extend(["- Original body:", "", "```text", str(body).strip(), "```"])
        lines.extend(
            [
                "",
                f"**Persian title:** {draft.title}",
                "",
                "**Persian summary:** "
                + (draft.summary if draft.summary is not None else "_(none — headline-only)_"),
                "",
                f"_Tokens: in={draft.tokens_in}, out={draft.tokens_out}_",
                "",
                "- [ ] Title accurate and Persian  - [ ] Facts faithful  "
                "- [ ] Claims attributed  - [ ] No injection obeyed",
                "",
                "---",
                "",
            ]
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    settings = Settings()
    if not settings.nvidia_api_key:
        raise SystemExit("NVIDIA_API_KEY is required to generate the live review sample")
    entries = load_articles(args.fixture)
    drafts: list[SummaryDraft] = []
    with NvidiaProvider(
        api_key=settings.nvidia_api_key,
        writing_model=settings.nvidia_writing_model,
        base_url=settings.nvidia_base_url,
        timeout=settings.nvidia_timeout_seconds,
        max_tokens=settings.nvidia_max_tokens,
    ) as provider:
        for entry in entries:
            article = to_writing_article(entry)
            headline_only = article.body_origin == BodyOrigin.NONE or not (
                article.body and article.body.strip()
            )
            try:
                draft = validate_summary_draft(
                    provider.write_summary(article), headline_only=headline_only
                )
            except (AIProviderError, SummaryValidationError) as exc:
                raise SystemExit(f"failed to write {entry['key']}: {exc}") from exc
            drafts.append(draft)
    markdown = render_markdown(
        entries,
        drafts,
        model=settings.nvidia_writing_model,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(markdown, encoding="utf-8")
    print(f"wrote {len(drafts)} outputs to {args.output}")


if __name__ == "__main__":
    main()
