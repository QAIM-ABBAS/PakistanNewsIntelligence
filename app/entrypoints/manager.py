"""Phase M2 manager bot process: read-only monitoring menu for owners."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from contextlib import suppress
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_service import (
    record_process_heartbeat,
    start_process_heartbeat,
)
from app.core.control_service import toggle_control_paused
from app.core.logging import configure_logging, get_logger
from app.core.runtime_config import load_runtime_config
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.manager_operations import (
    CONFIRM_DROP,
    CONFIRM_MARK_SENT,
    CONFIRM_RESEND,
    OperationError,
    approve_draft,
    cancel_confirmation,
    claim_confirmation,
    collect_item_detail,
    drop_failed_item,
    mark_sending_sent,
    prepare_item_confirmation,
    reject_draft,
    resend_sending_item,
    retry_failed_item,
)
from app.manager_service import collect_manager_snapshot
from app.manager_views import (
    MANAGER_CALLBACK_PREFIX,
    Screen,
    parse_manager_route,
    render_confirm_screen,
    render_item_screen,
    render_menu,
    render_screen,
)
from app.pipeline.stage import describe_error
from app.publishing.base import Publisher
from app.publishing.telegram import DEFAULT_API_BASE_URL, TelegramPublisher

POLL_SECONDS = 5.0
ERROR_ANSWER = "خطا در پردازش درخواست. / Request failed."
INVALID_BUTTON_ANSWER = "دکمه نامعتبر است. / Invalid button."
CANCEL_TEXT = "عملیات لغو شد / Cancelled. هیچ عملیات در انتظاری نیست / Nothing pending."
NOT_FOUND_ANSWER = "مورد پیدا نشد. / Item not found."
CONFIRMED_CANCEL_ANSWER = "عملیات لغو شد. / Cancelled."


def _answer_text(text: str) -> str:
    compact = " ".join(text.split())
    return compact[:200] if len(compact) > 200 else compact


def _is_owner_private(
    user: object,
    chat: object,
    allowed_user_ids: frozenset[int],
) -> bool:
    user_id = getattr(user, "id", None)
    chat_id = getattr(chat, "id", None)
    chat_type = getattr(chat, "type", None)
    return (
        isinstance(user_id, int)
        and not isinstance(user_id, bool)
        and user_id in allowed_user_ids
        and chat_type == "private"
        and chat_id == user_id
    )


def is_owner_private_message(
    message: Message | object,
    allowed_user_ids: Collection[int],
) -> bool:
    """True only for private-chat messages from an allowed numeric owner ID."""
    allowed = frozenset(int(value) for value in allowed_user_ids)
    return _is_owner_private(
        getattr(message, "from_user", None),
        getattr(message, "chat", None),
        allowed,
    )


def is_owner_private_callback(
    callback: CallbackQuery | object,
    allowed_user_ids: Collection[int],
) -> bool:
    """True only for button presses in a private chat from an allowed owner ID."""
    allowed = frozenset(int(value) for value in allowed_user_ids)
    message = getattr(callback, "message", None)
    chat = getattr(message, "chat", None) if message is not None else None
    return _is_owner_private(
        getattr(callback, "from_user", None),
        chat,
        allowed,
    )


def build_keyboard(screen: Screen) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=button.text, callback_data=button.callback_data)
                for button in row
            ]
            for row in screen.rows
        ]
    )


def make_start_handler(
    allowed_user_ids: Collection[int],
) -> Callable[[Message], Awaitable[None]]:
    allowed = frozenset(int(value) for value in allowed_user_ids)

    async def on_start(message: Message) -> None:
        if not is_owner_private_message(message, allowed):
            return
        screen = render_menu()
        await message.answer(screen.text, reply_markup=build_keyboard(screen))

    return on_start


def make_cancel_handler(
    allowed_user_ids: Collection[int],
) -> Callable[[Message], Awaitable[None]]:
    allowed = frozenset(int(value) for value in allowed_user_ids)

    async def on_cancel(message: Message) -> None:
        if not is_owner_private_message(message, allowed):
            return
        screen = render_menu()
        await message.answer(
            f"{CANCEL_TEXT}\n\n{screen.text}",
            reply_markup=build_keyboard(screen),
        )

    return on_cancel


def make_callback_handler(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    allowed_user_ids: Collection[int],
    *,
    clock: Callable[[], datetime] = utcnow,
    logger: logging.Logger | None = None,
    publisher: Publisher | None = None,
) -> Callable[[CallbackQuery], Awaitable[None]]:
    allowed = frozenset(int(value) for value in allowed_user_ids)
    log = logger or logging.getLogger(__name__)

    async def _detail(item_id: int, page: int = 0) -> Screen | None:
        detail = await asyncio.to_thread(
            collect_item_detail,
            session_factory,
            base_settings,
            item_id,
            history_page=page,
        )
        if detail is None:
            return None
        return render_item_screen(detail)

    async def _edit(callback: CallbackQuery, screen: Screen | None) -> None:
        if screen is None:
            return
        message = callback.message
        if message is not None:
            with suppress(Exception):
                await message.edit_text(
                    screen.text,
                    reply_markup=build_keyboard(screen),
                )

    async def _answer(callback: CallbackQuery, text: str | None = None) -> None:
        with suppress(Exception):
            await callback.answer(text)

    async def on_callback(callback: CallbackQuery) -> None:
        if not is_owner_private_callback(callback, allowed):
            return
        data = callback.data or ""
        route = parse_manager_route(data)
        if route is None:
            await _answer(callback, INVALID_BUTTON_ANSWER)
            return
        if route.kind == "noop":
            await _answer(callback)
            return
        user_id = getattr(callback.from_user, "id", None)
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            return
        actor = f"owner:{user_id}"
        answer_text: str | None = None
        try:
            if route.kind == "menu":
                screen = render_menu()
                await _edit(callback, screen)
                await _answer(callback)
                return
            if route.kind == "view":
                assert route.view is not None
                snapshot = await asyncio.to_thread(
                    collect_manager_snapshot,
                    session_factory,
                    base_settings,
                    now=clock(),
                )
                screen = render_screen(snapshot, route.view, route.page)
                await _edit(callback, screen)
                await _answer(callback)
                return
            if route.kind == "item":
                assert route.item_id is not None
                screen = await _detail(route.item_id, route.page)
                if screen is None:
                    await _answer(callback, NOT_FOUND_ANSWER)
                    return
                await _edit(callback, screen)
                await _answer(callback)
                return
            if route.kind == "control":
                assert route.key is not None
                change = await asyncio.to_thread(
                    toggle_control_paused,
                    session_factory,
                    route.key,
                    actor=actor,
                    now=clock(),
                )
                snapshot = await asyncio.to_thread(
                    collect_manager_snapshot,
                    session_factory,
                    base_settings,
                    now=clock(),
                )
                await _edit(callback, render_screen(snapshot, "controls", 0))
                await _answer(
                    callback,
                    _answer_text(
                        f"{change.key}: "
                        + ("paused / متوقف" if change.paused else "resumed / فعال")
                    ),
                )
                return
            if route.kind == "action":
                assert route.action is not None and route.item_id is not None
                item_id = route.item_id
                if route.action == "retry":
                    result = await asyncio.to_thread(
                        retry_failed_item,
                        session_factory,
                        item_id,
                        actor=actor,
                        now=clock(),
                    )
                    answer_text = result.message
                    await _edit(callback, await _detail(item_id))
                elif route.action == "approve":
                    result = await asyncio.to_thread(
                        approve_draft,
                        session_factory,
                        item_id,
                        actor=actor,
                        user_id=user_id,
                        base_settings=base_settings,
                        now=clock(),
                    )
                    answer_text = result.message
                    await _edit(callback, await _detail(item_id))
                elif route.action == "reject":
                    result = await asyncio.to_thread(
                        reject_draft,
                        session_factory,
                        item_id,
                        actor=actor,
                        user_id=user_id,
                        now=clock(),
                    )
                    answer_text = result.message
                    await _edit(callback, await _detail(item_id))
                else:
                    confirm_action = {
                        "drop": CONFIRM_DROP,
                        "mark_sent": CONFIRM_MARK_SENT,
                        "resend": CONFIRM_RESEND,
                    }[route.action]
                    record = await asyncio.to_thread(
                        prepare_item_confirmation,
                        session_factory,
                        item_id,
                        confirm_action,
                        actor=actor,
                        base_settings=base_settings,
                        now=clock(),
                    )
                    detail = await asyncio.to_thread(
                        collect_item_detail,
                        session_factory,
                        base_settings,
                        item_id,
                    )
                    if detail is None:
                        await _answer(callback, NOT_FOUND_ANSWER)
                        return
                    await _edit(
                        callback,
                        render_confirm_screen(detail, confirm_action, record.token),
                    )
                    answer_text = "Confirm required / تأیید لازم است."
                await _answer(callback, _answer_text(answer_text or ""))
                return
            if route.kind == "confirm":
                assert route.token is not None
                record = await asyncio.to_thread(
                    claim_confirmation,
                    session_factory,
                    route.token,
                    actor=actor,
                    now=clock(),
                )
                try:
                    item_id = int(record.entity_id)
                except ValueError:
                    await _answer(callback, INVALID_BUTTON_ANSWER)
                    return
                if record.action == CONFIRM_DROP:
                    result = await asyncio.to_thread(
                        drop_failed_item,
                        session_factory,
                        item_id,
                        actor=actor,
                        now=clock(),
                    )
                elif record.action == CONFIRM_MARK_SENT:
                    result = await asyncio.to_thread(
                        mark_sending_sent,
                        session_factory,
                        item_id,
                        actor=actor,
                        now=clock(),
                    )
                elif record.action == CONFIRM_RESEND:
                    result = await asyncio.to_thread(
                        resend_sending_item,
                        session_factory,
                        item_id,
                        publisher,
                        actor=actor,
                        base_settings=base_settings,
                        now=clock(),
                    )
                else:
                    await _answer(callback, INVALID_BUTTON_ANSWER)
                    return
                answer_text = result.message
                await _edit(callback, await _detail(item_id))
                await _answer(callback, _answer_text(answer_text))
                return
            if route.kind == "cancel_confirm":
                assert route.token is not None
                record = await asyncio.to_thread(
                    cancel_confirmation,
                    session_factory,
                    route.token,
                    actor=actor,
                    now=clock(),
                )
                try:
                    item_id = int(record.entity_id)
                except ValueError:
                    answer_text = CONFIRMED_CANCEL_ANSWER
                    await _answer(callback, _answer_text(answer_text))
                    return
                await _edit(callback, await _detail(item_id))
                await _answer(callback, CONFIRMED_CANCEL_ANSWER)
                return
            await _answer(callback, INVALID_BUTTON_ANSWER)
        except OperationError as exc:
            log.info("manager operation refused for %r: %s", data, exc)
            await _answer(callback, _answer_text(str(exc)))
        except Exception as exc:
            log.warning("manager screen failed for %r: %s", data, exc)
            await _answer(callback, ERROR_ANSWER)

    return on_callback


def build_dispatcher(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    allowed_user_ids: Collection[int],
    *,
    clock: Callable[[], datetime] = utcnow,
    logger: logging.Logger | None = None,
    publisher: Publisher | None = None,
) -> Dispatcher:
    """Build the manager dispatcher; every handler guards owner + private chat."""
    dispatcher = Dispatcher()
    router = Router(name="manager")
    start_handler = make_start_handler(allowed_user_ids)
    cancel_handler = make_cancel_handler(allowed_user_ids)
    callback_handler = make_callback_handler(
        session_factory,
        base_settings,
        allowed_user_ids,
        clock=clock,
        logger=logger,
        publisher=publisher,
    )
    router.message.register(start_handler, CommandStart())
    router.message.register(start_handler, Command("menu"))
    router.message.register(cancel_handler, Command("cancel"))
    router.callback_query.register(callback_handler, F.data.startswith(MANAGER_CALLBACK_PREFIX))
    dispatcher.include_router(router)
    return dispatcher


async def run_manager_heartbeat_loop(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    *,
    poll_seconds: float = POLL_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    max_cycles: int | None = None,
    clock: Callable[[], datetime] = utcnow,
    logger: logging.Logger | None = None,
) -> None:
    """Reload runtime config and write a manager heartbeat each cycle."""
    log = logger or logging.getLogger(__name__)
    current_log_level = [base_settings.log_level]
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            runtime = await asyncio.to_thread(load_runtime_config, session_factory, base_settings)
            if runtime.settings.log_level != current_log_level[0]:
                configure_logging(runtime.settings.log_level)
                current_log_level[0] = runtime.settings.log_level
            await asyncio.to_thread(
                record_process_heartbeat,
                session_factory,
                "manager",
                at=clock(),
                status="running",
            )
        except Exception as exc:
            error_text = describe_error(exc)
            log.warning("manager cycle failed: %s", error_text)
            with suppress(Exception):
                await asyncio.to_thread(
                    record_process_heartbeat,
                    session_factory,
                    "manager",
                    at=clock(),
                    status="error",
                    error=error_text,
                )
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        await sleep(poll_seconds)


async def run_manager(
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    log: logging.Logger | None = None,
    poll_seconds: float = POLL_SECONDS,
    clock: Callable[[], datetime] = utcnow,
) -> None:
    logger = log or get_logger(__name__)
    token = settings.manager_bot_token
    if not token:
        raise ValueError("MANAGER_BOT_TOKEN is required for the manager process")
    owner_ids = settings.effective_owner_ids()
    if not owner_ids:
        raise ValueError("TELEGRAM_OWNER_IDS must list at least one numeric Telegram user ID")
    allowed = frozenset(owner_ids)
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=None))
    publisher: TelegramPublisher | None = None
    bot_token = getattr(settings, "telegram_bot_token", None)
    if isinstance(bot_token, str) and bot_token.strip():
        api_base_url = getattr(settings, "telegram_api_base_url", DEFAULT_API_BASE_URL)
        timeout = getattr(settings, "telegram_timeout_seconds", 30.0)
        publisher = TelegramPublisher(
            token=bot_token,
            base_url=api_base_url if isinstance(api_base_url, str) else DEFAULT_API_BASE_URL,
            timeout=timeout if isinstance(timeout, (int, float)) else 30.0,
        )
    dispatcher = build_dispatcher(
        session_factory,
        settings,
        allowed,
        clock=clock,
        logger=logger,
        publisher=publisher,
    )
    loop_task = asyncio.create_task(
        run_manager_heartbeat_loop(
            session_factory,
            settings,
            poll_seconds=poll_seconds,
            clock=clock,
            logger=logger,
        )
    )
    try:
        logger.info("manager bot started")
        await dispatcher.start_polling(bot, handle_signals=False, close_bot_session=False)
    finally:
        loop_task.cancel()
        with suppress(asyncio.CancelledError):
            await loop_task
        if publisher is not None:
            publisher.close()
        await bot.session.close()


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.manager")
    if not settings.manager_bot_token:
        raise SystemExit("MANAGER_BOT_TOKEN is required for the manager process; set it in .env")
    if not settings.effective_owner_ids():
        raise SystemExit(
            "TELEGRAM_OWNER_IDS must list at least one numeric Telegram user ID; set it in .env"
        )
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        session_factory = make_session_factory(engine)
        start_process_heartbeat(session_factory, "manager")
        asyncio.run(run_manager(settings, session_factory, log=log))
    except KeyboardInterrupt:
        log.info("manager bot stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
