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
from app.core.logging import configure_logging, get_logger
from app.core.runtime_config import load_runtime_config
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.manager_service import collect_manager_snapshot
from app.manager_views import (
    MANAGER_CALLBACK_PREFIX,
    MANAGER_NOOP_CALLBACK,
    Screen,
    parse_manager_callback,
    render_menu,
    render_screen,
)
from app.pipeline.stage import describe_error

POLL_SECONDS = 5.0
ERROR_ANSWER = "خطا در پردازش درخواست. / Request failed."
INVALID_BUTTON_ANSWER = "دکمه نامعتبر است. / Invalid button."
CANCEL_TEXT = "عملیات لغو شد / Cancelled. هیچ عملیات در انتظاری نیست / Nothing pending."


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
) -> Callable[[CallbackQuery], Awaitable[None]]:
    allowed = frozenset(int(value) for value in allowed_user_ids)
    log = logger or logging.getLogger(__name__)

    async def on_callback(callback: CallbackQuery) -> None:
        if not is_owner_private_callback(callback, allowed):
            return
        data = callback.data or ""
        if data == MANAGER_NOOP_CALLBACK:
            with suppress(Exception):
                await callback.answer()
            return
        route = parse_manager_callback(data)
        if route is None:
            with suppress(Exception):
                await callback.answer(INVALID_BUTTON_ANSWER)
            return
        view, page = route
        try:
            if view == "menu":
                screen = render_menu()
            else:
                snapshot = await asyncio.to_thread(
                    collect_manager_snapshot,
                    session_factory,
                    base_settings,
                    now=clock(),
                )
                screen = render_screen(snapshot, view, page)
        except Exception as exc:
            log.warning("manager screen failed for %r: %s", data, exc)
            with suppress(Exception):
                await callback.answer(ERROR_ANSWER)
            return

        message = callback.message
        if message is not None:
            with suppress(Exception):
                await message.edit_text(
                    screen.text,
                    reply_markup=build_keyboard(screen),
                )
        with suppress(Exception):
            await callback.answer()

    return on_callback


def build_dispatcher(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    allowed_user_ids: Collection[int],
    *,
    clock: Callable[[], datetime] = utcnow,
    logger: logging.Logger | None = None,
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
    dispatcher = build_dispatcher(
        session_factory,
        settings,
        allowed,
        clock=clock,
        logger=logger,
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
