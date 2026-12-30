"""Runner: claim one due item per stage with FOR UPDATE SKIP LOCKED and apply retry rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.ai.base import AIProvider
from app.core.runtime_config import RuntimeConfig, resolve_item_runtime_config
from app.core.statuses import MAX_ATTEMPTS, ItemStatus
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.select import SelectStage
from app.pipeline.stage import DeferredError, PermanentError, Stage, StageContext, describe_error
from app.pipeline.submit import SubmitStage
from app.pipeline.write import WriteStage
from app.publishing.base import Publisher

# Automatic stages in flow order. Approval (bot) and sending are triggered separately.
AUTO_STAGES: tuple[Stage, ...] = (
    ExtractStage(),
    DedupeStage(),
    SelectStage(),
    WriteStage(),
    SubmitStage(),
)


@dataclass(frozen=True, slots=True)
class StageOutcome:
    stage: str
    item_id: int
    status: ItemStatus
    attempts: int = 0
    error: str | None = None

    @property
    def retry_scheduled(self) -> bool:
        return self.error is not None and self.status not in (
            ItemStatus.FAILED,
            ItemStatus.SENDING,
        )


def run_stage_once(
    session_factory: sessionmaker[Session],
    stage: Stage,
    *,
    ai: AIProvider | None = None,
    publisher: Publisher | None = None,
    now: datetime | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    runtime_config: RuntimeConfig | None = None,
) -> StageOutcome | None:
    """Claim the next due item for `stage` and move it to the next status.

    Returns None when no item is due. The stage runs in one transaction so a
    failure rolls the item back to its previous status; a second transaction
    then records the attempt (keep status + backoff, or failed after
    max_attempts / PermanentError).
    """
    effective_now = now or utcnow()
    item_id: int | None = None
    try:
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            if repos.pipeline_controls.is_stage_paused(stage.name):
                return None
            item = repos.items.claim_next_for_update(stage.from_status, now=effective_now)
            if item is None:
                return None
            item_id = item.id
            if item.config_version_id is not None:
                item_runtime = resolve_item_runtime_config(
                    repos,
                    item,
                    base_settings=(runtime_config.settings if runtime_config is not None else None),
                    active_config=runtime_config,
                )
                if item_runtime is None:
                    item_runtime = runtime_config
            else:
                item_runtime = runtime_config
            ctx = StageContext(
                repos=repos,
                ai=ai,
                publisher=publisher,
                now=effective_now,
                runtime_config=item_runtime,
            )
            stage.process(item, ctx)
            if item.status == stage.from_status:
                raise RuntimeError(
                    f"stage {stage.name!r} left item {item_id} in {item.status.value!r}"
                )
            status = item.status
        return StageOutcome(stage=stage.name, item_id=item_id, status=status)
    except DeferredError as exc:
        if item_id is None:
            raise
        error = describe_error(exc)
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            item = repos.items.get(item_id)
            if item is None:
                raise LookupError(f"item {item_id} disappeared while recording deferral") from exc
            repos.items.defer(
                item, until=exc.retry_at, reason=error, actor="processor", at=effective_now
            )
            return StageOutcome(
                stage=stage.name,
                item_id=item_id,
                status=item.status,
                attempts=item.attempts,
                error=error,
            )
    except Exception as exc:
        if item_id is None:
            # The claim itself failed (e.g. database outage); nothing to record.
            raise
        error = describe_error(exc)
        permanent = isinstance(exc, PermanentError)
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            item = repos.items.get(item_id)
            if item is None:
                raise LookupError(f"item {item_id} disappeared while recording failure") from exc
            repos.items.record_failure(
                item,
                error,
                now=effective_now,
                permanent=permanent,
                max_attempts=max_attempts,
                actor="processor",
            )
            return StageOutcome(
                stage=stage.name,
                item_id=item_id,
                status=item.status,
                attempts=item.attempts,
                error=error,
            )


def run_automatic_stages(
    session_factory: sessionmaker[Session],
    *,
    ai: AIProvider | None = None,
    stages: tuple[Stage, ...] = AUTO_STAGES,
    now: datetime | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    runtime_config: RuntimeConfig | None = None,
) -> list[StageOutcome]:
    """Drain all automatic stages in order until nothing is due."""
    outcomes: list[StageOutcome] = []
    for stage in stages:
        while True:
            outcome = run_stage_once(
                session_factory,
                stage,
                ai=ai,
                now=now,
                max_attempts=max_attempts,
                runtime_config=runtime_config,
            )
            if outcome is None:
                break
            outcomes.append(outcome)
    return outcomes
