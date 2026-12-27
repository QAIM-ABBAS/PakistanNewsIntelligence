"""Phase 4 labelled-set evaluation: 20 post + 20 skip + duplicate pairs (fa/en)."""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.ai.base import ArticleForScoring
from app.ai.fake import FakeAIProvider
from app.core.filters import load_filters_config
from app.core.statuses import ItemStatus
from app.pipeline.dedupe import DedupeStage
from app.pipeline.runner import run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.similarity import matches_any_keyword, prepare_keyword, title_similarity
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source
from tests.phase4_support import ROOT, concept_embedding, load_labelled_set


def _item_url(key: str) -> str:
    return f"https://example.test/phase4/eval/{key}"


def _truncate_items(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.execute(
            text("TRUNCATE TABLE publications, outputs, items RESTART IDENTITY CASCADE")
        )


def test_labelled_selection_set_measures_perfect_decisions(
    session_factory: sessionmaker[Session],
) -> None:
    config = load_filters_config(ROOT / "config" / "filters.yaml")
    data = load_labelled_set()
    seed_source(session_factory)

    labels: dict[str, str] = {}
    scores: dict[str, str] = {}
    seed_ids: dict[int, str] = {}
    for label, group in (("post", "post"), ("skip", "skip")):
        for entry in data["selection"][group]:
            url = _item_url(entry["key"])
            item = seed_item(
                session_factory,
                url=url,
                title=entry["title"],
                body=entry["body"],
                language=entry["language"],
                status=ItemStatus.DEDUPED,
                fetched_at=NOW,
            )
            labels[url] = label
            scores[url] = json.dumps(entry["score"])
            seed_ids[item.id] = url

    scored_urls: list[str] = []

    def score_handler(article: ArticleForScoring) -> str:
        url = article.url
        scored_urls.append(url)
        assert url in scores, f"unexpected article scored: {url}"
        return scores[url]

    ai = FakeAIProvider(score_handler=score_handler)
    stage = SelectStage(keywords=config.keywords, selection=config.selection)
    outcomes = []
    while True:
        outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
        if outcome is None:
            break
        outcomes.append(outcome)

    assert len(outcomes) == 40
    predicted: dict[str, ItemStatus] = {}
    for outcome in outcomes:
        assert outcome.error is None
        predicted[seed_ids[outcome.item_id]] = outcome.status

    # Keyword pre-filter: the 10 skip items with no keyword never reach the AI.
    keywords = [prepare_keyword(keyword) for keyword in config.keywords]
    no_keyword_skips = [
        _item_url(entry["key"])
        for entry in data["selection"]["skip"]
        if not matches_any_keyword(entry["title"], entry["body"], keywords)
    ]
    assert len(no_keyword_skips) == 10
    assert set(scored_urls).isdisjoint(no_keyword_skips)
    assert len(scored_urls) == 30  # 20 post + 10 keyword-bearing skip items

    tp = fp = fn = tn = 0
    for url, label in labels.items():
        selected = predicted[url] == ItemStatus.SELECTED
        if label == "post" and selected:
            tp += 1
        elif label == "post" and not selected:
            fn += 1
        elif label == "skip" and selected:
            fp += 1
        else:
            assert predicted[url] == ItemStatus.IRRELEVANT
            tn += 1

    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    accuracy = (tp + tn) / (tp + tn + fp + fn)
    assert (tp, fp, fn, tn) == (20, 0, 0, 20)
    assert precision == recall == accuracy == 1.0

    # Stored score fields match the validated AI response for keyword-bearing items.
    for entry in data["selection"]["post"]:
        url = _item_url(entry["key"])
        item_id = next(key for key, value in seed_ids.items() if value == url)
        stored = fetch_item(session_factory, item_id)
        assert stored.importance == entry["score"]["importance"]
        assert stored.category == entry["score"]["category"]


def test_labelled_duplicate_pairs_measures_perfect_decisions(
    session_factory: sessionmaker[Session],
) -> None:
    config = load_filters_config(ROOT / "config" / "filters.yaml")
    data = load_labelled_set()
    seed_source(session_factory)

    tp = fp = fn = tn = 0
    for pair in data["duplicate_pairs"]:
        _truncate_items(session_factory)
        first, second = pair["first"], pair["second"]
        original = seed_item(
            session_factory,
            url=first["url"],
            title=first["title"],
            body=first["body"],
            language=first["language"],
            status=ItemStatus.EXTRACTED,
            fetched_at=NOW,
        )
        candidate = seed_item(
            session_factory,
            url=second["url"],
            title=second["title"],
            body=second["body"],
            language=second["language"],
            status=ItemStatus.EXTRACTED,
            fetched_at=NOW,
        )
        ai = FakeAIProvider(embed_handler=concept_embedding)
        stage = DedupeStage(config.dedupe)

        first_outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
        assert first_outcome is not None and first_outcome.item_id == original.id
        assert first_outcome.status == ItemStatus.DEDUPED
        second_outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
        assert second_outcome is not None and second_outcome.item_id == candidate.id
        assert second_outcome.error is None

        stored = fetch_item(session_factory, candidate.id)
        predicted_duplicate = stored.status == ItemStatus.DUPLICATE
        if bool(pair["duplicate"]) != predicted_duplicate:
            raise AssertionError(
                f"pair {pair['key']}: expected duplicate={pair['duplicate']}, "
                f"got status={stored.status.value}"
            )
        if predicted_duplicate:
            assert stored.duplicate_of == original.id
        else:
            assert stored.status == ItemStatus.DEDUPED
            assert stored.duplicate_of is None

        if pair["duplicate"] and predicted_duplicate:
            tp += 1
        elif pair["duplicate"] and not predicted_duplicate:
            fn += 1
        elif not pair["duplicate"] and predicted_duplicate:
            fp += 1
        else:
            tn += 1

    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    accuracy = (tp + tn) / (tp + tn + fp + fn)
    assert (tp, fp, fn, tn) == (7, 0, 0, 3)
    assert precision == recall == accuracy == 1.0

    # Cross-language pairs must be caught by embeddings, not title similarity.
    cross_language = [
        pair
        for pair in data["duplicate_pairs"]
        if pair["duplicate"] and pair["first"]["language"] != pair["second"]["language"]
    ]
    assert len(cross_language) == 3
    for pair in cross_language:
        similarity = title_similarity(pair["first"]["title"], pair["second"]["title"])
        assert similarity < config.dedupe.title_similarity_threshold
