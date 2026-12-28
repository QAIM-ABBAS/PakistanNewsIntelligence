"""Processor entrypoint: extraction, dedupe, relevance selection and Persian writing."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from datetime import datetime

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.base import AIProvider
from app.ai.composite import CompositeAIProvider
from app.ai.nvidia import NvidiaProvider
from app.ai.voyage import VoyageEmbeddingProvider
from app.core.embedding import EmbedProvider
from app.core.filters import load_filters_config
from app.core.logging import configure_logging, get_logger
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.extraction import WebPageExtractor, make_page_client
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import StageOutcome, run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.stage import Stage
from app.pipeline.write import WriteStage

POLL_SECONDS = 5.0


def _report_stuck_sending(log: logging.Logger, _settings: Settings, engine: Engine) -> None:
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        stuck = [item.id for item in Repositories.for_session(session).items.stuck_in_sending()]
    if stuck:
        log.warning(
            "items left in 'sending' need human review (never resent automatically): %s",
            stuck,
        )


def run_processor_loop(
    session_factory: sessionmaker[Session],
    stages: Stage | Sequence[Stage],
    *,
    ai: AIProvider | None = None,
    poll_seconds: float = POLL_SECONDS,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    max_cycles: int | None = None,
) -> None:
    """Drain due items for every stage in order, then sleep; repeat until stopped."""
    log = logger or get_logger(__name__)
    if isinstance(stages, Stage) or not isinstance(stages, Sequence):
        stage_list: tuple[Stage, ...] = (stages,)
    else:
        stage_list = tuple(stages)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        for stage in stage_list:
            while True:
                try:
                    outcome: StageOutcome | None = run_stage_once(
                        session_factory, stage, ai=ai, now=clock()
                    )
                except SQLAlchemyError as exc:
                    log.warning("processor cycle failed (database unavailable?): %s", exc)
                    break
                if outcome is None:
                    break
                if outcome.error:
                    log.warning(
                        "stage %s failed for item %d (%s): %s",
                        outcome.stage,
                        outcome.item_id,
                        outcome.status.value,
                        outcome.error,
                    )
                else:
                    log.info(
                        "stage %s moved item %d -> %s",
                        outcome.stage,
                        outcome.item_id,
                        outcome.status.value,
                    )
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(poll_seconds)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.processor")
    filters = load_filters_config(settings.filters_config_path)
    if not settings.nvidia_api_key:
        raise SystemExit("NVIDIA_API_KEY is required for scoring and writing; set it in .env")
    if settings.embed_provider is EmbedProvider.VOYAGE and not settings.voyage_api_key:
        raise SystemExit("VOYAGE_API_KEY is required when EMBED_PROVIDER=voyage; set it in .env")
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        _report_stuck_sending(log, settings, engine)
        session_factory = make_session_factory(engine)
        with ExitStack() as stack:
            client = stack.enter_context(make_page_client(settings.extract_timeout_seconds))
            nvidia_provider = stack.enter_context(
                NvidiaProvider(
                    api_key=settings.nvidia_api_key,
                    scoring_model=settings.nvidia_scoring_model,
                    writing_model=settings.nvidia_writing_model,
                    embedding_model=settings.nvidia_embedding_model,
                    base_url=settings.nvidia_base_url,
                    timeout=settings.nvidia_timeout_seconds,
                    max_tokens=settings.nvidia_max_tokens,
                )
            )
            if settings.embed_provider is EmbedProvider.VOYAGE:
                voyage_key = settings.voyage_api_key
                if not voyage_key:
                    raise SystemExit(
                        "VOYAGE_API_KEY is required when EMBED_PROVIDER=voyage; set it in .env"
                    )
                embedder = stack.enter_context(
                    VoyageEmbeddingProvider(
                        api_key=voyage_key,
                        model=settings.voyage_embedding_model,
                        fallback_model=settings.voyage_embedding_model_fallback,
                        base_url=settings.voyage_base_url,
                        timeout=settings.voyage_timeout_seconds,
                    )
                )
                provider: AIProvider = CompositeAIProvider(chat=nvidia_provider, embedder=embedder)
            else:
                provider = nvidia_provider
            dimension = provider.embedding_dimension
            log.info(
                "embedding provider: provider=%s model=%s tag=%s vector_dimension=%s",
                settings.embed_provider.value,
                (
                    settings.voyage_embedding_model
                    if settings.embed_provider is EmbedProvider.VOYAGE
                    else settings.nvidia_embedding_model
                ),
                provider.embedding_tag,
                dimension if dimension is not None else "unknown",
            )
            extractor = WebPageExtractor(
                client,
                timeout=settings.extract_timeout_seconds,
                site_delay_seconds=settings.extract_site_delay_seconds,
            )
            stages: tuple[Stage, ...] = (
                ExtractStage(extractor, min_chars=settings.extract_min_chars),
                DedupeStage(filters.dedupe),
                SelectStage(keywords=filters.keywords, selection=filters.selection),
                WriteStage(
                    daily_spend_limit_usd=settings.ai_daily_spend_limit_usd,
                    input_price_per_million_usd=settings.nvidia_input_price_per_million_usd,
                    output_price_per_million_usd=settings.nvidia_output_price_per_million_usd,
                ),
            )
            log.info(
                "processor started (extraction, dedupe, relevance selection and Persian writing)"
            )
            run_processor_loop(session_factory, stages, ai=provider, logger=log)
    except KeyboardInterrupt:
        log.info("processor stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
