"""Processor entrypoint: extraction, dedupe, relevance selection and Persian writing."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from datetime import datetime

import httpx
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.base import AIProvider
from app.ai.composite import CompositeAIProvider
from app.ai.jina import JinaEmbeddingProvider
from app.ai.nvidia import NvidiaProvider
from app.core.config_service import (
    record_process_heartbeat,
    start_process_heartbeat,
)
from app.core.embedding import EmbedProvider
from app.core.logging import configure_logging, get_logger
from app.core.runtime_config import RuntimeConfig, load_runtime_config
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.extraction import WebPageExtractor, make_page_client
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import StageOutcome, run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.stage import Stage, describe_error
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
    config_loader: Callable[[], RuntimeConfig] | None = None,
    stage_factory: Callable[[RuntimeConfig], Sequence[Stage]] | None = None,
    provider_factory: Callable[[RuntimeConfig], AIProvider] | None = None,
    after_cycle: Callable[[datetime, str | None], None] | None = None,
) -> None:
    """Drain due items for every stage in order, then sleep; repeat until stopped.

    With `config_loader`, the active DB config is reloaded every cycle and stages
    and provider can be rebuilt from that snapshot (picked up without restart).
    """
    log = logger or get_logger(__name__)
    if isinstance(stages, Stage) or not isinstance(stages, Sequence):
        stage_list: tuple[Stage, ...] = (stages,)
    else:
        stage_list = tuple(stages)
    cycles = 0
    if config_loader is None:
        while max_cycles is None or cycles < max_cycles:
            error_text: str | None = None
            for stage in stage_list:
                while True:
                    try:
                        outcome: StageOutcome | None = run_stage_once(
                            session_factory, stage, ai=ai, now=clock()
                        )
                    except SQLAlchemyError as exc:
                        log.warning("processor cycle failed (database unavailable?): %s", exc)
                        error_text = describe_error(exc)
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
            if after_cycle is not None:
                after_cycle(clock(), error_text)
            if max_cycles is not None and cycles >= max_cycles:
                break
            sleep(poll_seconds)
        return

    while max_cycles is None or cycles < max_cycles:
        error_text = None
        runtime: RuntimeConfig | None = None
        cycle_stages: tuple[Stage, ...] = ()
        cycle_ai = ai
        try:
            runtime = config_loader()
            if stage_factory is not None:
                cycle_stages = tuple(stage_factory(runtime))
            else:
                cycle_stages = stage_list
            if provider_factory is not None:
                cycle_ai = provider_factory(runtime)
        except Exception as exc:
            log.warning("processor config/provider cycle failed: %s", exc)
            error_text = describe_error(exc)
            runtime = None
        if runtime is not None:
            for stage in cycle_stages:
                while True:
                    try:
                        outcome = run_stage_once(
                            session_factory,
                            stage,
                            ai=cycle_ai,
                            now=clock(),
                            runtime_config=runtime,
                        )
                    except SQLAlchemyError as exc:
                        log.warning("processor cycle failed (database unavailable?): %s", exc)
                        error_text = describe_error(exc)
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
        if after_cycle is not None:
            after_cycle(clock(), error_text)
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(poll_seconds)


def _provider_settings_key(settings: Settings) -> tuple[object, ...]:
    return (
        settings.embed_provider,
        settings.jina_embedding_model,
        settings.jina_timeout_seconds,
        settings.nvidia_scoring_model,
        settings.nvidia_writing_model,
        settings.nvidia_embedding_model,
        settings.nvidia_timeout_seconds,
        settings.nvidia_max_tokens,
    )


class _ProviderManager:
    """Builds the provider from effective settings and rebuilds when they change."""

    def __init__(self, base_settings: Settings, log: logging.Logger) -> None:
        self._base = base_settings
        self._log = log
        self._provider: AIProvider | None = None
        self._key: tuple[object, ...] | None = None

    def get(self, settings: Settings) -> AIProvider:
        key = _provider_settings_key(settings)
        if self._provider is not None and key == self._key:
            return self._provider
        self.close()
        if not self._base.nvidia_api_key:
            raise RuntimeError("NVIDIA_API_KEY is required for scoring and writing")
        nvidia = NvidiaProvider(
            api_key=self._base.nvidia_api_key,
            scoring_model=settings.nvidia_scoring_model,
            writing_model=settings.nvidia_writing_model,
            embedding_model=settings.nvidia_embedding_model,
            base_url=self._base.nvidia_base_url,
            timeout=settings.nvidia_timeout_seconds,
            max_tokens=settings.nvidia_max_tokens,
        )
        if settings.embed_provider is EmbedProvider.JINA:
            if not self._base.jina_api_key:
                nvidia.close()
                raise RuntimeError("JINA_API_KEY is required when EMBED_PROVIDER=jina")
            try:
                embedder = JinaEmbeddingProvider(
                    api_key=self._base.jina_api_key,
                    model=settings.jina_embedding_model,
                    base_url=self._base.jina_base_url,
                    timeout=settings.jina_timeout_seconds,
                )
            except Exception:
                nvidia.close()
                raise
            provider: AIProvider = CompositeAIProvider(chat=nvidia, embedder=embedder)
        else:
            provider = nvidia
        dimension = provider.embedding_dimension
        self._log.info(
            "embedding provider: provider=%s model=%s tag=%s vector_dimension=%s",
            settings.embed_provider.value,
            (
                settings.jina_embedding_model
                if settings.embed_provider is EmbedProvider.JINA
                else settings.nvidia_embedding_model
            ),
            provider.embedding_tag,
            dimension if dimension is not None else "unknown",
        )
        self._provider = provider
        self._key = key
        return provider

    def close(self) -> None:
        if self._provider is not None:
            close = getattr(self._provider, "close", None)
            if callable(close):
                close()
        self._provider = None
        self._key = None


class _ExtractorManager:
    """Keeps one extractor sharing robots/throttle state, rebuilding on settings change."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self._key: tuple[float, float] | None = None
        self._extractor: WebPageExtractor | None = None

    def get(self, settings: Settings) -> WebPageExtractor:
        key = (settings.extract_timeout_seconds, settings.extract_site_delay_seconds)
        if self._extractor is None or key != self._key:
            self._extractor = WebPageExtractor(
                self._client,
                timeout=settings.extract_timeout_seconds,
                site_delay_seconds=settings.extract_site_delay_seconds,
            )
            self._key = key
        return self._extractor


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.processor")
    if not settings.nvidia_api_key:
        raise SystemExit("NVIDIA_API_KEY is required for scoring and writing; set it in .env")
    if settings.embed_provider is EmbedProvider.JINA and not settings.jina_api_key:
        raise SystemExit("JINA_API_KEY is required when EMBED_PROVIDER=jina; set it in .env")
    engine = make_engine(settings.database_url)
    providers: _ProviderManager | None = None
    try:
        wait_for_database(engine, log)
        _report_stuck_sending(log, settings, engine)
        session_factory = make_session_factory(engine)
        start_process_heartbeat(session_factory, "processor")
        providers = _ProviderManager(settings, log)
        current_log_level = [settings.log_level]

        def load_config() -> RuntimeConfig:
            runtime = load_runtime_config(session_factory, settings)
            if runtime.settings.log_level != current_log_level[0]:
                configure_logging(runtime.settings.log_level)
                current_log_level[0] = runtime.settings.log_level
            return runtime

        assert providers is not None
        with ExitStack() as stack:
            client = stack.enter_context(make_page_client(settings.extract_timeout_seconds))
            extractors = _ExtractorManager(client)

            def stage_factory(runtime: RuntimeConfig) -> tuple[Stage, ...]:
                cfg = runtime.settings
                extractor = extractors.get(cfg)
                return (
                    ExtractStage(extractor, min_chars=cfg.extract_min_chars),
                    DedupeStage(runtime.filters.dedupe),
                    SelectStage(
                        keywords=runtime.filters.keywords,
                        selection=runtime.filters.selection,
                    ),
                    WriteStage(
                        daily_spend_limit_usd=cfg.ai_daily_spend_limit_usd,
                        input_price_per_million_usd=cfg.nvidia_input_price_per_million_usd,
                        output_price_per_million_usd=cfg.nvidia_output_price_per_million_usd,
                    ),
                )

            def provider_factory(runtime: RuntimeConfig) -> AIProvider:
                assert providers is not None
                return providers.get(runtime.settings)

            def after_cycle(now: datetime, error: str | None) -> None:
                try:
                    record_process_heartbeat(
                        session_factory,
                        "processor",
                        at=now,
                        status="running" if error is None else "error",
                        error=error,
                    )
                except Exception as exc:
                    log.warning("could not record processor heartbeat: %s", exc)

            log.info(
                "processor started (extraction, dedupe, relevance selection and Persian writing)"
            )
            run_processor_loop(
                session_factory,
                (),
                logger=log,
                config_loader=load_config,
                stage_factory=stage_factory,
                provider_factory=provider_factory,
                after_cycle=after_cycle,
            )
    except KeyboardInterrupt:
        log.info("processor stopped")
    finally:
        if providers is not None:
            providers.close()
        engine.dispose()


if __name__ == "__main__":
    main()
