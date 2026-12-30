"""Bot process: submit ready items, notify approvers, handle buttons and publish."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.types import CallbackQuery
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_service import (
    record_process_heartbeat,
    start_process_heartbeat,
)
from app.core.control_service import load_paused_controls
from app.core.controls import ControlKey, is_effectively_paused
from app.core.logging import configure_logging, get_logger
from app.core.publishing import PublishingMode
from app.core.runtime_config import RuntimeConfig, load_runtime_config
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.monitoring import AlertOutcome, AlertPolicy, send_admin_alerts
from app.pipeline.approve import DecisionOutcome, handle_approval_callback
from app.pipeline.notify import NotificationOutcome, notify_pending_approvals
from app.pipeline.runner import StageOutcome, run_stage_once
from app.pipeline.send import SendOutcome, send_approved
from app.pipeline.stage import describe_error
from app.pipeline.submit import SubmitStage
from app.publishing.base import AdminNotifier, DraftNotifier, Publisher
from app.publishing.telegram import (
    TelegramAdminNotifier,
    TelegramDraftNotifier,
    TelegramPublisher,
)
from app.publishing.templates import APPROVE_PREFIX, REJECT_PREFIX

POLL_SECONDS = 5.0
CYCLE_ERROR_ANSWER = "خطا در پردازش درخواست."


@dataclass(frozen=True, slots=True)
class BotCycleResult:
    submitted: tuple[StageOutcome, ...]
    notifications: tuple[NotificationOutcome, ...]
    sends: tuple[SendOutcome, ...]
    alerts: tuple[AlertOutcome, ...] = ()


def _log_stuck_sending(log: logging.Logger, session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        stuck = [item.id for item in Repositories.for_session(session).items.stuck_in_sending()]
    if stuck:
        log.warning(
            "items left in 'sending' need human review (never resent automatically): %s",
            stuck,
        )


def run_bot_cycle(
    session_factory: sessionmaker[Session],
    *,
    publisher: Publisher,
    mode: PublishingMode,
    channel: str,
    notifier: DraftNotifier | None = None,
    approver_ids: Sequence[int | str] = (),
    admin_notifier: AdminNotifier | None = None,
    admin_chat_ids: Sequence[int | str] = (),
    alert_policy: AlertPolicy | None = None,
    now: datetime | None = None,
    logger: logging.Logger | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> BotCycleResult:
    """Submit ready items, notify approvers (approval mode), then publish approved items."""
    log = logger or logging.getLogger(__name__)
    if not channel.strip():
        raise ValueError("channel must not be empty")
    if mode is PublishingMode.APPROVAL and notifier is None:
        raise ValueError("notifier is required in approval mode")
    timestamp = now or utcnow()
    paused = load_paused_controls(session_factory)

    stage = SubmitStage(mode=mode, channel=channel)
    submitted: list[StageOutcome] = []
    if not is_effectively_paused(paused, ControlKey.SUBMIT.value):
        while True:
            outcome = run_stage_once(
                session_factory,
                stage,
                now=timestamp,
                runtime_config=runtime_config,
            )
            if outcome is None:
                break
            submitted.append(outcome)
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

    notifications: list[NotificationOutcome] = []
    if mode is PublishingMode.APPROVAL and not is_effectively_paused(
        paused, ControlKey.NOTIFY.value
    ):
        assert notifier is not None
        notifications = notify_pending_approvals(
            session_factory,
            notifier,
            approver_ids=approver_ids,
            now=timestamp,
            logger=log,
            runtime_config=runtime_config,
        )
        for notification in notifications:
            if notification.error is None:
                log.info(
                    "draft for item %d sent to approver %s (message %s)",
                    notification.item_id,
                    notification.approver_id,
                    notification.message_id,
                )

    sends: list[SendOutcome] = []
    if not is_effectively_paused(paused, ControlKey.SEND.value):
        sends = send_approved(
            session_factory,
            publisher,
            channel=channel,
            now=timestamp,
            runtime_config=runtime_config,
        )
    for send in sends:
        if send.error:
            log.warning(
                "publish failed for item %d (left in %s): %s",
                send.item_id,
                send.status.value,
                send.error,
            )
        else:
            log.info("published item %d (message_id=%s)", send.item_id, send.message_id)

    alerts: tuple[AlertOutcome, ...] = ()
    if admin_notifier is not None and admin_chat_ids and alert_policy is not None:
        try:
            alerts = tuple(
                send_admin_alerts(
                    session_factory,
                    admin_notifier,
                    chat_ids=admin_chat_ids,
                    policy=alert_policy,
                    now=timestamp,
                    log=log,
                )
            )
        except Exception as exc:
            log.warning("admin alert check failed: %s", exc)

    return BotCycleResult(
        submitted=tuple(submitted),
        notifications=tuple(notifications),
        sends=tuple(sends),
        alerts=alerts,
    )


async def run_bot_loop(
    cycle: Callable[[], object],
    *,
    poll_seconds: float = POLL_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    max_cycles: int | None = None,
    logger: logging.Logger | None = None,
) -> None:
    """Run `cycle` in a worker thread, then sleep; keep going when a cycle fails."""
    log = logger or logging.getLogger(__name__)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            await asyncio.to_thread(cycle)
        except Exception as exc:
            log.warning("bot cycle failed: %s", exc)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        await sleep(poll_seconds)


def make_decision_handler(
    session_factory: sessionmaker[Session],
    notifier: DraftNotifier,
    *,
    allowed_user_ids: Sequence[int],
    channel: str,
    logger: logging.Logger | None = None,
    config_loader: Callable[[], RuntimeConfig] | None = None,
) -> Callable[[CallbackQuery], Awaitable[None]]:
    """Build the aiogram callback handler for Approve/Reject button taps.

    When `config_loader` is provided, allowed approvers and the target channel
    are resolved from the active DB config at callback time (no restart needed).
    """
    allowed = frozenset(int(value) for value in allowed_user_ids)
    log = logger or logging.getLogger(__name__)

    async def on_decision(callback: CallbackQuery) -> None:
        message = callback.message
        chat_id = message.chat.id if message is not None else callback.from_user.id
        message_id = message.message_id if message is not None else 0
        try:
            runtime: RuntimeConfig | None = None
            resolved_allowed = allowed
            resolved_channel = channel
            if config_loader is not None:
                runtime = await asyncio.to_thread(config_loader)
                resolved_allowed = frozenset(
                    int(value) for value in runtime.settings.telegram_approver_ids
                )
                resolved_channel = runtime.settings.telegram_channel_id or channel
            outcome: DecisionOutcome = await asyncio.to_thread(
                handle_approval_callback,
                session_factory,
                notifier,
                callback_data=callback.data,
                user_id=callback.from_user.id,
                allowed_user_ids=resolved_allowed,
                channel=resolved_channel,
                chat_id=chat_id,
                message_id=message_id,
                logger=log,
                runtime_config=runtime,
            )
        except Exception as exc:
            log.warning("approval callback failed: %s", exc)
            with suppress(Exception):
                await callback.answer(CYCLE_ERROR_ANSWER)
            return
        with suppress(Exception):
            await callback.answer(outcome.answer_text)

    return on_decision


def build_dispatcher(
    handler: Callable[[CallbackQuery], Awaitable[None]],
) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.callback_query.register(
        handler,
        F.data.startswith(APPROVE_PREFIX) | F.data.startswith(REJECT_PREFIX),
    )
    return dispatcher


async def run_bot(
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    log: logging.Logger | None = None,
    poll_seconds: float = POLL_SECONDS,
) -> None:
    logger = log or get_logger(__name__)
    token = settings.telegram_bot_token
    channel = settings.telegram_channel_id
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required for the bot process")
    if not channel:
        raise ValueError("TELEGRAM_CHANNEL_ID is required for the bot process")

    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=None))
    publisher = TelegramPublisher(
        token=token,
        base_url=settings.telegram_api_base_url,
        timeout=settings.telegram_timeout_seconds,
    )
    notifier = TelegramDraftNotifier(
        token=token,
        base_url=settings.telegram_api_base_url,
        timeout=settings.telegram_timeout_seconds,
    )
    admin_notifier = TelegramAdminNotifier(
        token=token,
        base_url=settings.telegram_api_base_url,
        timeout=settings.telegram_timeout_seconds,
    )
    current_log_level = [settings.log_level]
    logged_admin_disabled = [False]

    def load_config() -> RuntimeConfig:
        runtime = load_runtime_config(session_factory, settings)
        if runtime.settings.log_level != current_log_level[0]:
            configure_logging(runtime.settings.log_level)
            current_log_level[0] = runtime.settings.log_level
        return runtime

    handler = make_decision_handler(
        session_factory,
        notifier,
        allowed_user_ids=settings.telegram_approver_ids,
        channel=channel,
        logger=logger,
        config_loader=load_config,
    )
    dispatcher = build_dispatcher(handler)

    def cycle() -> BotCycleResult:
        error_text: str | None = None
        try:
            runtime = load_config()
            cfg = runtime.settings
            publisher.set_timeout(cfg.telegram_timeout_seconds)
            notifier.set_timeout(cfg.telegram_timeout_seconds)
            admin_notifier.set_timeout(cfg.telegram_timeout_seconds)
            active_channel = cfg.telegram_channel_id
            if not active_channel:
                raise ValueError("TELEGRAM_CHANNEL_ID is required for the bot process")
            approver_ids = cfg.telegram_approver_ids
            admin_chat_ids = cfg.telegram_admin_chat_ids or approver_ids
            if not admin_chat_ids and not logged_admin_disabled[0]:
                logger.warning(
                    "admin alerts disabled: set TELEGRAM_ADMIN_CHAT_IDS or TELEGRAM_APPROVER_IDS"
                )
                logged_admin_disabled[0] = True
            result = run_bot_cycle(
                session_factory,
                publisher=publisher,
                notifier=notifier,
                mode=cfg.publishing_mode,
                channel=active_channel,
                approver_ids=approver_ids,
                admin_notifier=admin_notifier,
                admin_chat_ids=admin_chat_ids,
                alert_policy=AlertPolicy.from_settings(cfg),
                logger=logger,
                runtime_config=runtime,
            )
            return result
        except Exception as exc:
            error_text = describe_error(exc)
            raise
        finally:
            try:
                record_process_heartbeat(
                    session_factory,
                    "bot",
                    at=utcnow(),
                    status="running" if error_text is None else "error",
                    error=error_text,
                )
            except Exception as exc:
                logger.warning("could not record bot heartbeat: %s", exc)

    loop_task = asyncio.create_task(run_bot_loop(cycle, poll_seconds=poll_seconds, logger=logger))
    try:
        logger.info("bot started (publishing_mode=%s)", settings.publishing_mode.value)
        await dispatcher.start_polling(bot, handle_signals=False, close_bot_session=False)
    finally:
        loop_task.cancel()
        with suppress(asyncio.CancelledError):
            await loop_task
        await bot.session.close()
        publisher.close()
        notifier.close()
        admin_notifier.close()


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.bot")
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required for the bot process; set it in .env")
    if not settings.telegram_channel_id:
        raise SystemExit("TELEGRAM_CHANNEL_ID is required for the bot process; set it in .env")
    if settings.publishing_mode is PublishingMode.APPROVAL and not settings.telegram_approver_ids:
        raise SystemExit(
            "TELEGRAM_APPROVER_IDS must list at least one Telegram user ID in approval mode"
        )
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        session_factory = make_session_factory(engine)
        start_process_heartbeat(session_factory, "bot")
        _log_stuck_sending(log, session_factory)
        asyncio.run(run_bot(settings, session_factory, log=log))
    except KeyboardInterrupt:
        log.info("bot stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
