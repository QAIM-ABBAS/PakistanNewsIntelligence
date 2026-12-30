"""Phase M2 bilingual (Persian + English) read-only manager bot screens."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.controls import ControlKey, parse_control_key
from app.core.statuses import ItemStatus
from app.manager_operations import CONFIRM_DROP, CONFIRM_MARK_SENT, CONFIRM_RESEND, ItemDetail
from app.manager_service import ItemSummary, ManagerSnapshot, ProcessHealth

MANAGER_CALLBACK_PREFIX = "mgr:"
MANAGER_MENU_CALLBACK = "mgr:menu"
MANAGER_NOOP_CALLBACK = "mgr:noop"
MANAGER_VIEW_PREFIX = "mgr:view:"
MANAGER_ITEM_PREFIX = "mgr:item:"
MANAGER_ACTION_PREFIX = "mgr:act:"
MANAGER_CONTROL_PREFIX = "mgr:ctl:"
MANAGER_CONFIRM_PREFIX = "mgr:confirm:"
MANAGER_CANCEL_CONFIRM_PREFIX = "mgr:cfc:"
MANAGER_VIEW_KEYS: tuple[str, ...] = (
    "status",
    "queue",
    "sources",
    "filters",
    "ai",
    "prompts",
    "publishing",
    "users",
    "stats",
    "logs",
    "system",
)
MANAGER_OPS_VIEW_KEYS: tuple[str, ...] = ("failed", "approvals", "sending", "controls")
MANAGER_RENDERABLE_VIEW_KEYS: tuple[str, ...] = MANAGER_VIEW_KEYS + MANAGER_OPS_VIEW_KEYS
MANAGER_ACTION_KEYS: tuple[str, ...] = (
    "retry",
    "drop",
    "approve",
    "reject",
    "mark_sent",
    "resend",
)
MENU_ROWS: tuple[tuple[str, ...], ...] = (
    ("status", "queue"),
    ("sources", "filters"),
    ("ai", "prompts"),
    ("publishing", "users"),
    ("stats", "logs"),
    ("system",),
)
VIEW_LABELS: dict[str, str] = {
    "status": "📊 وضعیت / Status",
    "queue": "📋 صف / Queue",
    "sources": "📰 منابع / Sources",
    "filters": "🧹 فیلترها / Filters",
    "ai": "🤖 هوش مصنوعی / AI",
    "prompts": "📝 پرامپت‌ها / Prompts",
    "publishing": "📤 انتشار / Publishing",
    "users": "👥 کاربران / Users",
    "stats": "📈 آمار / Stats",
    "logs": "🧾 گزارش‌ها / Logs",
    "system": "⚙️ سیستم / System",
}
VIEW_TITLES: dict[str, str] = {
    "status": "وضعیت / Status",
    "queue": "صف / Queue",
    "sources": "منابع / Sources",
    "filters": "فیلترها / Filters",
    "ai": "هوش مصنوعی / AI",
    "prompts": "پرامپت‌ها / Prompts",
    "publishing": "انتشار / Publishing",
    "users": "کاربران / Users",
    "stats": "آمار / Stats",
    "logs": "گزارش‌ها / Logs",
    "system": "سیستم / System",
}
PROCESS_STATE_LABELS: dict[str, str] = {
    "running": "running / فعال",
    "error": "error / خطا",
    "stale": "stale / قدیمی",
    "missing": "missing / ناموجود",
}
STATUS_LABELS_FA: dict[ItemStatus, str] = {
    ItemStatus.NEW: "جدید",
    ItemStatus.EXTRACTED: "استخراج‌شده",
    ItemStatus.DEDUPED: "تکراری‌زدایی‌شده",
    ItemStatus.SELECTED: "انتخاب‌شده",
    ItemStatus.READY: "آماده",
    ItemStatus.PENDING_APPROVAL: "در انتظار تأیید",
    ItemStatus.APPROVED: "تأییدشده",
    ItemStatus.SENDING: "در حال ارسال",
    ItemStatus.PUBLISHED: "منتشرشده",
    ItemStatus.DUPLICATE: "تکراری",
    ItemStatus.IRRELEVANT: "نامرتبط",
    ItemStatus.REJECTED: "ردشده",
    ItemStatus.FAILED: "ناموفق",
}
SOURCE_PAGE_SIZE = 6
FAILURE_PAGE_SIZE = 5
USER_PAGE_SIZE = 10
ITEM_LIST_PAGE_SIZE = 5
OPS_VIEW_LABELS: dict[str, str] = {
    "failed": "موارد ناموفق / Failed items",
    "approvals": "در انتظار تأیید / Pending approval",
    "sending": "گیرکرده در ارسال / Stuck sending",
    "controls": "کنترل توقف / Pause controls",
}
OPS_VIEW_TITLES: dict[str, str] = {
    "failed": "موارد ناموفق / Failed items",
    "approvals": "در انتظار تأیید / Pending approval",
    "sending": "گیرکرده در ارسال / Stuck sending",
    "controls": "کنترل‌ها / Controls",
}
CONFIRM_ACTION_LABELS: dict[str, str] = {
    CONFIRM_DROP: "حذف مورد ناموفق / Drop failed item",
    CONFIRM_MARK_SENT: "ثبت به‌عنوان ارسال‌شده / Mark as sent",
    CONFIRM_RESEND: "ارسال مجدد / Resend",
}


@dataclass(frozen=True, slots=True)
class ButtonSpec:
    text: str
    callback_data: str


@dataclass(frozen=True, slots=True)
class Screen:
    text: str
    rows: tuple[tuple[ButtonSpec, ...], ...]


@dataclass(frozen=True, slots=True)
class ManagerRoute:
    kind: str  # view, item, action, control, confirm, cancel_confirm
    view: str | None = None
    page: int = 0
    item_id: int | None = None
    action: str | None = None
    key: str | None = None
    token: str | None = None


def view_callback(view: str, page: int = 0) -> str:
    if view not in MANAGER_RENDERABLE_VIEW_KEYS:
        raise ValueError(f"unknown manager view: {view!r}")
    if page < 0:
        raise ValueError("page must be >= 0")
    return f"{MANAGER_VIEW_PREFIX}{view}:{page}"


def item_callback(item_id: int, page: int = 0) -> str:
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        raise ValueError("item_id must be a positive integer")
    if page < 0:
        raise ValueError("page must be >= 0")
    return f"{MANAGER_ITEM_PREFIX}{item_id}:{page}"


def item_action_callback(action: str, item_id: int) -> str:
    if action not in MANAGER_ACTION_KEYS:
        raise ValueError(f"unknown manager action: {action!r}")
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        raise ValueError("item_id must be a positive integer")
    return f"{MANAGER_ACTION_PREFIX}{action}:{item_id}"


def control_callback(key: ControlKey | str) -> str:
    control = parse_control_key(str(key))
    return f"{MANAGER_CONTROL_PREFIX}{control.value}"


def confirm_callback(token: str) -> str:
    if not token or len(token) > 64:
        raise ValueError("invalid confirmation token")
    return f"{MANAGER_CONFIRM_PREFIX}{token}"


def cancel_confirm_callback(token: str) -> str:
    if not token or len(token) > 64:
        raise ValueError("invalid confirmation token")
    return f"{MANAGER_CANCEL_CONFIRM_PREFIX}{token}"


def parse_manager_callback(data: str) -> tuple[str, int] | None:
    """Parse a menu or view callback into (view, page), or None if invalid."""
    if data == MANAGER_MENU_CALLBACK:
        return "menu", 0
    if not data.startswith(MANAGER_VIEW_PREFIX):
        return None
    parts = data[len(MANAGER_VIEW_PREFIX) :].split(":")
    if len(parts) != 2:
        return None
    view, raw_page = parts
    if view not in MANAGER_RENDERABLE_VIEW_KEYS or not raw_page.isdigit():
        return None
    return view, int(raw_page)


def _parse_token(raw: str) -> str | None:
    if not 4 <= len(raw) <= 64:
        return None
    if not all(character.isalnum() or character in "_-" for character in raw):
        return None
    return raw


def parse_manager_route(data: str) -> ManagerRoute | None:
    """Parse every manager callback route; None when malformed/unknown."""
    if data == MANAGER_NOOP_CALLBACK:
        return ManagerRoute(kind="noop")
    parsed_view = parse_manager_callback(data)
    if parsed_view is not None:
        view, page = parsed_view
        if view == "menu":
            return ManagerRoute(kind="menu")
        return ManagerRoute(kind="view", view=view, page=page)
    if data.startswith(MANAGER_ITEM_PREFIX):
        parts = data[len(MANAGER_ITEM_PREFIX) :].split(":")
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            return None
        item_id = int(parts[0])
        if item_id <= 0:
            return None
        return ManagerRoute(kind="item", item_id=item_id, page=int(parts[1]))
    if data.startswith(MANAGER_ACTION_PREFIX):
        parts = data[len(MANAGER_ACTION_PREFIX) :].split(":")
        if len(parts) != 2 or parts[0] not in MANAGER_ACTION_KEYS or not parts[1].isdigit():
            return None
        item_id = int(parts[1])
        if item_id <= 0:
            return None
        return ManagerRoute(kind="action", action=parts[0], item_id=item_id)
    if data.startswith(MANAGER_CONTROL_PREFIX):
        raw = data[len(MANAGER_CONTROL_PREFIX) :]
        try:
            control = parse_control_key(raw)
        except ValueError:
            return None
        return ManagerRoute(kind="control", key=control.value)
    if data.startswith(MANAGER_CONFIRM_PREFIX):
        token = _parse_token(data[len(MANAGER_CONFIRM_PREFIX) :])
        if token is None:
            return None
        return ManagerRoute(kind="confirm", token=token)
    if data.startswith(MANAGER_CANCEL_CONFIRM_PREFIX):
        token = _parse_token(data[len(MANAGER_CANCEL_CONFIRM_PREFIX) :])
        if token is None:
            return None
        return ManagerRoute(kind="cancel_confirm", token=token)
    return None


def _button(text: str, callback_data: str) -> ButtonSpec:
    return ButtonSpec(text=text, callback_data=callback_data)


def _menu_rows() -> tuple[tuple[ButtonSpec, ...], ...]:
    return tuple(
        tuple(_button(VIEW_LABELS[key], view_callback(key)) for key in row) for row in MENU_ROWS
    )


def render_menu() -> Screen:
    text = (
        "🤖 ربات مدیریت / Manager bot\n\n"
        "منوی اصلی / Main menu\n"
        "یکی از بخش‌ها را انتخاب کنید. / Choose a section."
    )
    return Screen(text=text, rows=_menu_rows())


def _short(value: str | None, limit: int = 300) -> str:
    if value is None:
        return "-"
    text = " ".join(value.split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _dt(value: datetime | None) -> str:
    if value is None:
        return "never / هرگز"
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _secret_map(snapshot: ManagerSnapshot) -> dict[str, bool]:
    return {entry.name: entry.is_set for entry in snapshot.secrets}


def _secret_text(is_set: bool) -> str:
    return "set / تنظیم‌شده" if is_set else "missing / تنظیم‌نشده"


def _paginate[T](items: tuple[T, ...], page: int, page_size: int) -> tuple[tuple[T, ...], int, int]:
    total_pages = max(1, (len(items) + page_size - 1) // page_size)
    safe_page = min(max(0, page), total_pages - 1)
    start = safe_page * page_size
    return items[start : start + page_size], safe_page, total_pages


def _navigation_rows(view: str, page: int, total_pages: int) -> list[tuple[ButtonSpec, ...]]:
    rows: list[tuple[ButtonSpec, ...]] = []
    if total_pages > 1:
        pagination: list[ButtonSpec] = []
        if page > 0:
            pagination.append(_button("« قبلی / Prev", view_callback(view, page - 1)))
        pagination.append(
            _button(
                f"صفحه {page + 1}/{total_pages} / Page {page + 1}/{total_pages}",
                MANAGER_NOOP_CALLBACK,
            )
        )
        if page + 1 < total_pages:
            pagination.append(_button("بعدی / Next »", view_callback(view, page + 1)))
        rows.append(tuple(pagination))
    rows.append((_button("« بازگشت / Back", MANAGER_MENU_CALLBACK),))
    return rows


def _ops_navigation_rows(view: str, page: int, total_pages: int) -> list[tuple[ButtonSpec, ...]]:
    rows: list[tuple[ButtonSpec, ...]] = []
    if total_pages > 1:
        pagination: list[ButtonSpec] = []
        if page > 0:
            pagination.append(_button("« قبلی / Prev", view_callback(view, page - 1)))
        pagination.append(
            _button(
                f"صفحه {page + 1}/{total_pages} / Page {page + 1}/{total_pages}",
                MANAGER_NOOP_CALLBACK,
            )
        )
        if page + 1 < total_pages:
            pagination.append(_button("بعدی / Next »", view_callback(view, page + 1)))
        rows.append(tuple(pagination))
    rows.append(
        (
            _button("« صف / Queue", view_callback("queue")),
            _button("منوی اصلی / Main menu", MANAGER_MENU_CALLBACK),
        )
    )
    return rows


def _screen(
    view: str,
    text: str,
    *,
    page: int = 0,
    total_pages: int = 1,
    extra_rows: Sequence[tuple[ButtonSpec, ...]] = (),
) -> Screen:
    return Screen(
        text=text,
        rows=tuple(extra_rows) + tuple(_navigation_rows(view, page, total_pages)),
    )


def _ops_screen(
    view: str,
    text: str,
    *,
    page: int = 0,
    total_pages: int = 1,
    extra_rows: Sequence[tuple[ButtonSpec, ...]] = (),
) -> Screen:
    return Screen(
        text=text,
        rows=tuple(extra_rows) + tuple(_ops_navigation_rows(view, page, total_pages)),
    )


def _process_error_line(process: ProcessHealth) -> str:
    return (
        f"• {process.process}: {PROCESS_STATE_LABELS.get(process.state, process.state)}"
        f" — {_short(process.last_error)}"
    )


def _render_status(snapshot: ManagerSnapshot) -> Screen:
    lines = [VIEW_TITLES["status"], ""]
    config_version = (
        f"#{snapshot.runtime.version_id}"
        if snapshot.runtime.version_id is not None
        else "env/files (unseeded) / فایل‌ها و env"
    )
    lines.append(f"نسخه پیکربندی / Config version: {config_version}")
    lines.append("")
    lines.append("فرایندها / Processes:")
    for process in snapshot.processes:
        state = PROCESS_STATE_LABELS.get(process.state, process.state)
        line = (
            f"• {process.process}: {state} — آخرین مشاهده / last seen: {_dt(process.last_seen_at)}"
        )
        if process.last_error:
            line += f" — خطا / error: {_short(process.last_error, 160)}"
        lines.append(line)
    today = snapshot.today
    paused_controls = [state for state in snapshot.controls if state.paused]
    paused_text = (
        ", ".join(state.key for state in paused_controls) if paused_controls else "none / ندارد"
    )
    lines.extend(
        [
            "",
            f"توقف‌ها / Paused controls: {paused_text}",
            f"صف فعال / Active queue: {snapshot.active_queue_count}",
            f"در حال ارسال / Sending: {snapshot.count_for(ItemStatus.SENDING)}",
            f"ناموفق / Failed: {snapshot.count_for(ItemStatus.FAILED)}",
            f"پست‌های امروز / Today's posts: {today.posts}",
            f"هزینه امروز / Today's spend: ${today.estimated_cost_usd:.6f}",
            f"سقف امروز / Daily limit: ${today.daily_spend_limit_usd:.6f}",
        ]
    )
    return _screen(
        "status",
        "\n".join(lines),
        extra_rows=((_button("⏯ کنترل توقف / Pause controls", view_callback("controls")),),),
    )


def _render_queue(snapshot: ManagerSnapshot) -> Screen:
    lines = [
        VIEW_TITLES["queue"],
        "",
        "شمارش بر اساس وضعیت / Counts by status:",
    ]
    for entry in snapshot.queue_counts:
        lines.append(f"• {entry.status.value} / {STATUS_LABELS_FA[entry.status]}: {entry.count}")
    lines.extend(
        [
            "",
            f"صف فعال / Active queue: {snapshot.active_queue_count}",
            f"همه آیتم‌ها / All items: {sum(entry.count for entry in snapshot.queue_counts)}",
        ]
    )
    return _screen(
        "queue",
        "\n".join(lines),
        extra_rows=(
            (
                _button(
                    f"❌ {OPS_VIEW_LABELS['failed']} ({snapshot.count_for(ItemStatus.FAILED)})",
                    view_callback("failed"),
                ),
                _button(
                    f"⏳ {OPS_VIEW_LABELS['approvals']} "
                    f"({snapshot.count_for(ItemStatus.PENDING_APPROVAL)})",
                    view_callback("approvals"),
                ),
            ),
            (
                _button(
                    f"📨 {OPS_VIEW_LABELS['sending']} ({snapshot.count_for(ItemStatus.SENDING)})",
                    view_callback("sending"),
                ),
                _button(
                    f"⏯ {OPS_VIEW_LABELS['controls']}",
                    view_callback("controls"),
                ),
            ),
        ),
    )


def _render_sources(snapshot: ManagerSnapshot, page: int) -> Screen:
    entries, safe_page, total_pages = _paginate(snapshot.sources, page, SOURCE_PAGE_SIZE)
    lines = [
        VIEW_TITLES["sources"],
        f"آخرین موفقیت و خطا / Last success and error — صفحه / page {safe_page + 1}/{total_pages}",
        "",
    ]
    if not entries:
        lines.append("منبعی در پایگاه‌داده نیست / No sources in the database.")
    for source in entries:
        status = "enabled / فعال" if source.enabled else "disabled / غیرفعال"
        last_error = _short(source.last_error) if source.last_error else "none / ندارد"
        lines.extend(
            [
                f"• {source.source_id} — {source.name} ({source.source_type}) — {status}",
                f"  آخرین موفقیت / Last success: {_dt(source.last_success_at)}",
                f"  آخرین خطا / Last error: {last_error}",
            ]
        )
    return _screen("sources", "\n".join(lines), page=safe_page, total_pages=total_pages)


def _render_filters(snapshot: ManagerSnapshot) -> Screen:
    filters = snapshot.runtime.filters
    dedupe = filters.dedupe
    selection = filters.selection
    keywords = ", ".join(filters.keywords)
    lines = [
        VIEW_TITLES["filters"],
        "فقط خواندنی / Read-only",
        "",
        f"کلیدواژه‌ها / Keywords ({len(filters.keywords)}): {keywords}",
        "",
        "تکراری‌زدایی / Dedupe:",
        f"• window_hours: {dedupe.window_hours}",
        f"• title_similarity_threshold: {dedupe.title_similarity_threshold}",
        f"• embedding_similarity_threshold: {dedupe.embedding_similarity_threshold}",
        f"• embedding_max_chars: {dedupe.embedding_max_chars}",
        "",
        "انتخاب / Selection:",
        f"• min_relevance: {selection.min_relevance}",
        f"• min_importance: {selection.min_importance}",
    ]
    return _screen("filters", "\n".join(lines))


def _render_ai(snapshot: ManagerSnapshot) -> Screen:
    settings = snapshot.runtime.settings
    secrets = _secret_map(snapshot)
    embedding_model = (
        settings.jina_embedding_model
        if settings.embed_provider.value == "jina"
        else settings.nvidia_embedding_model
    )
    lines = [
        VIEW_TITLES["ai"],
        "فقط خواندنی / Read-only",
        "",
        f"ارائه‌دهنده امبدینگ / Embed provider: {settings.embed_provider.value}",
        f"مدل امبدینگ / Embedding model: {embedding_model}",
        f"مدل انتخاب / Scoring model: {settings.nvidia_scoring_model}",
        f"مدل نگارش / Writing model: {settings.nvidia_writing_model}",
        f"Jina timeout: {settings.jina_timeout_seconds}s",
        f"NVIDIA timeout: {settings.nvidia_timeout_seconds}s",
        f"NVIDIA max tokens: {settings.nvidia_max_tokens}",
        f"سقف هزینه روزانه / Daily spend limit: ${settings.ai_daily_spend_limit_usd:.6f}",
        f"قیمت ورودی / Input price per 1M: ${settings.nvidia_input_price_per_million_usd}",
        f"قیمت خروجی / Output price per 1M: ${settings.nvidia_output_price_per_million_usd}",
        "",
        "کلیدهای API / API keys:",
        f"• JINA_API_KEY: {_secret_text(secrets.get('JINA_API_KEY', False))}",
        f"• NVIDIA_API_KEY: {_secret_text(secrets.get('NVIDIA_API_KEY', False))}",
    ]
    return _screen("ai", "\n".join(lines))


def _render_prompts(snapshot: ManagerSnapshot) -> Screen:
    lines = [
        VIEW_TITLES["prompts"],
        "فقط خواندنی / Read-only",
        "",
        "نسخه‌های فعال / Active versions:",
    ]
    for key in sorted(snapshot.runtime.prompts):
        prompt = snapshot.runtime.prompts[key]
        lines.append(f"• {key}: {prompt.version} ({len(prompt.content)} chars / نویسه)")
    if not snapshot.runtime.prompts:
        lines.append("هیچ پرامپتی فعال نیست / No active prompts.")
    return _screen("prompts", "\n".join(lines))


def _render_publishing(snapshot: ManagerSnapshot) -> Screen:
    settings = snapshot.runtime.settings
    secrets = _secret_map(snapshot)
    approvers = ", ".join(str(value) for value in settings.telegram_approver_ids) or "-"
    admin_chats = ", ".join(str(value) for value in settings.telegram_admin_chat_ids) or (
        "fallback to approvers / پیش‌فرض تأییدکنندگان"
    )
    template = snapshot.runtime.template
    lines = [
        VIEW_TITLES["publishing"],
        "فقط خواندنی / Read-only",
        "",
        f"حالت انتشار / Publishing mode: {settings.publishing_mode.value}",
        f"کانال / Channel: {settings.telegram_channel_id or 'missing / تنظیم‌نشده'}",
        f"تأییدکنندگان / Approvers: {approvers}",
        f"چت‌های هشدار / Admin chats: {admin_chats}",
        f"TELEGRAM_BOT_TOKEN: {_secret_text(secrets.get('TELEGRAM_BOT_TOKEN', False))}",
        f"قالب پیام / Template source_label: {_short(template.get('source_label'), 100)}",
        f"قالب پیام / Template date_label: {_short(template.get('date_label'), 100)}",
        f"قالب پیام / Template link_label: {_short(template.get('link_label'), 100)}",
    ]
    return _screen("publishing", "\n".join(lines))


def _render_users(snapshot: ManagerSnapshot, page: int) -> Screen:
    entries, safe_page, total_pages = _paginate(snapshot.admins, page, USER_PAGE_SIZE)
    lines = [
        VIEW_TITLES["users"],
        "شناسه مالکان از env خوانده می‌شود / Owner IDs come from .env",
        f"صفحه / page {safe_page + 1}/{total_pages}",
        "",
    ]
    if not entries:
        lines.append("هیچ کاربری ثبت نشده / No admins recorded.")
    for admin in entries:
        lines.append(f"• {admin.role}: {admin.telegram_user_id}")
    return _screen("users", "\n".join(lines), page=safe_page, total_pages=total_pages)


def _render_stats(snapshot: ManagerSnapshot) -> Screen:
    today = snapshot.today
    lines = [
        VIEW_TITLES["stats"],
        f"امروز به وقت UTC / Today (UTC): {today.day_start.date().isoformat()}",
        f"بازه / Range: {_dt(today.day_start)} — {_dt(today.day_end)}",
        "",
        f"پست‌های امروز / Today's posts: {today.posts}",
        f"توکن ورودی / Tokens in: {today.tokens_in}",
        f"توکن خروجی / Tokens out: {today.tokens_out}",
        f"هزینه تخمینی / Estimated spend: ${today.estimated_cost_usd:.6f}",
        f"سقف روزانه / Daily limit: ${today.daily_spend_limit_usd:.6f}",
        f"قیمت ورودی / Input price per 1M: ${today.input_price_per_million_usd}",
        f"قیمت خروجی / Output price per 1M: ${today.output_price_per_million_usd}",
    ]
    return _screen("stats", "\n".join(lines))


def _render_logs(snapshot: ManagerSnapshot, page: int) -> Screen:
    entries, safe_page, total_pages = _paginate(snapshot.recent_failures, page, FAILURE_PAGE_SIZE)
    lines = [
        VIEW_TITLES["logs"],
        f"شکست‌های اخیر / Recent failures — صفحه / page {safe_page + 1}/{total_pages}",
        "",
    ]
    if not entries:
        lines.append("هیچ شکست اخیری ثبت نشده / No recent failures.")
    for failure in entries:
        lines.extend(
            [
                f"• #{failure.item_id} ({failure.source_id}) — "
                f"{failure.status.value} / {STATUS_LABELS_FA[failure.status]} "
                f"— attempts / تلاش: {failure.attempts}",
                f"  خطا / Error: {_short(failure.last_error)}",
                f"  دریافت / Fetched: {_dt(failure.fetched_at)}",
            ]
        )
    process_errors = [
        process
        for process in snapshot.processes
        if process.state in {"error", "stale"} and process.last_error
    ]
    if process_errors:
        lines.extend(["", "خطاهای فرایند / Process errors:"])
        lines.extend(_process_error_line(process) for process in process_errors)
    return _screen("logs", "\n".join(lines), page=safe_page, total_pages=total_pages)


def _render_system(snapshot: ManagerSnapshot) -> Screen:
    config_version = (
        f"#{snapshot.runtime.version_id}"
        if snapshot.runtime.version_id is not None
        else "env/files (unseeded) / فایل‌ها و env"
    )
    lines = [
        VIEW_TITLES["system"],
        f"نسخه پیکربندی / Config version: {config_version}",
        "",
        "سلامت فرایندها / Process health:",
    ]
    for process in snapshot.processes:
        lines.extend(
            [
                f"• {process.process}: {PROCESS_STATE_LABELS.get(process.state, process.state)}",
                f"  شروع / Started: {_dt(process.started_at)}",
                f"  آخرین مشاهده / Last seen: {_dt(process.last_seen_at)}",
                f"  آخرین چرخه / Last cycle: {_dt(process.last_cycle_at)}",
                f"  آخرین خطا / Last error: {_short(process.last_error)}",
            ]
        )
    lines.extend(["", "وضعیت رازها / Secret status (set / missing only):"])
    for secret in snapshot.secrets:
        lines.append(f"• {secret.name}: {_secret_text(secret.is_set)}")
    return _screen("system", "\n".join(lines))


def _render_controls(snapshot: ManagerSnapshot) -> Screen:
    lines = [
        OPS_VIEW_TITLES["controls"],
        "توقف کلی و هر مرحله / Global and per-stage pause",
        "",
    ]
    action_rows: list[tuple[ButtonSpec, ...]] = []
    for state in snapshot.controls:
        state_label = "paused / متوقف" if state.paused else "running / فعال"
        updated = f"{_dt(state.updated_at)} ({state.updated_by})" if state.updated_at else "-"
        lines.append(f"• {state.key}: {state_label} — {updated}")
        label = "▶ ادامه / Resume" if state.paused else "⏸ توقف / Pause"
        action_rows.append((_button(f"{label} — {state.key}", control_callback(state.key)),))
    return _ops_screen("controls", "\n".join(lines), extra_rows=action_rows)


def _render_item_list(
    snapshot: ManagerSnapshot,
    view: str,
    items: tuple[ItemSummary, ...],
    page: int,
) -> Screen:
    entries, safe_page, total_pages = _paginate(items, page, ITEM_LIST_PAGE_SIZE)
    lines = [
        OPS_VIEW_TITLES[view],
        f"صفحه / page {safe_page + 1}/{total_pages}",
        "",
    ]
    if not entries:
        lines.append("موردی نیست / No items.")
    item_rows: list[tuple[ButtonSpec, ...]] = []
    for item in entries:
        lines.extend(
            [
                f"• #{item.item_id} — {item.title}",
                f"  منبع / Source: {item.source_id} — attempts / تلاش: {item.attempts}",
                f"  خطا / Error: {_short(item.last_error, 160)}",
                f"  دریافت / Fetched: {_dt(item.fetched_at)}",
            ]
        )
        item_rows.append(
            (
                _button(
                    f"#{item.item_id} — مشاهده / View",
                    item_callback(item.item_id, 0),
                ),
            )
        )
    return _ops_screen(
        view,
        "\n".join(lines),
        page=safe_page,
        total_pages=total_pages,
        extra_rows=item_rows,
    )


def _render_operations_item(detail: ItemDetail) -> Screen:
    lines = [
        f"جزئیات مورد / Item details #{detail.item_id}",
        f"وضعیت / Status: {detail.status.value} / {STATUS_LABELS_FA[detail.status]}",
        f"منبع / Source: {detail.source_id} — {detail.source_name}",
        f"عنوان / Title: {detail.title}",
        f"لینک / URL: {detail.canonical_url}",
        f"زبان / Language: {detail.language} — body_origin: {detail.body_origin}",
        f"اهمیت / Importance: {detail.importance if detail.importance is not None else '-'}"
        f" — دسته / Category: {detail.category or '-'}",
        f"تلاش‌ها / Attempts: {detail.attempts}",
        f"آخرین خطا / Last error: {_short(detail.last_error, 250)}",
        f"دریافت / Fetched: {_dt(detail.fetched_at)}",
        f"انتشار منبع / Published: {_dt(detail.published_at)}",
        f"نسخه پیکربندی / Config version: "
        f"{f'#{detail.config_version_id}' if detail.config_version_id is not None else '-'}",
    ]
    if detail.duplicate_of is not None:
        lines.append(f"تکراری از / Duplicate of: #{detail.duplicate_of}")
    if detail.status is ItemStatus.PENDING_APPROVAL:
        lines.append(
            f"کانال فعال / Active channel: {detail.active_channel or 'missing / تنظیم‌نشده'}"
        )
    if detail.body_excerpt:
        lines.extend(["", "متن / Body:", detail.body_excerpt])
    if detail.output is not None:
        lines.extend(
            [
                "",
                f"خروجی / Output #{detail.output.id}:",
                f"  عنوان / Title: {detail.output.title_text}",
                f"  خلاصه / Summary: {_short(detail.output.body_text, 400)}",
                f"  مدل / Model: {detail.output.model} — prompt: {detail.output.prompt_version}",
                f"  توکن / Tokens: in={detail.output.tokens_in} out={detail.output.tokens_out}",
                f"  ایجاد / Created: {_dt(detail.output.created_at)}",
            ]
        )
    if detail.publications:
        lines.extend(["", "انتشارها / Publications:"])
        for publication in detail.publications:
            lines.append(
                f"• #{publication.id} channel: {publication.channel} — "
                f"message_id: {publication.message_id or '-'} — "
                f"approved_by: {publication.approved_by or '-'} — "
                f"sent_at: {_dt(publication.sent_at)}"
            )
    lines.extend(
        [
            "",
            f"تاریخچه / History — صفحه / page "
            f"{detail.history_page + 1}/{detail.history_total_pages} "
            f"({detail.history_total} entries / رویداد)",
        ]
    )
    if not detail.history:
        lines.append("تاریخچه‌ای ثبت نشده / No history recorded.")
    for entry in detail.history:
        status_change = ""
        if entry.from_status or entry.to_status:
            status_change = f" [{entry.from_status or '-'} -> {entry.to_status or '-'}]"
        detail_text = ""
        if entry.details:
            detail_text = f" — {_short(json.dumps(entry.details, ensure_ascii=False), 160)}"
        lines.append(
            f"• {_dt(entry.created_at)} {entry.actor} {entry.action}{status_change}{detail_text}"
        )
    rows: list[tuple[ButtonSpec, ...]] = []
    if detail.status is ItemStatus.FAILED:
        rows.append(
            (
                _button("↻ تلاش مجدد / Retry", item_action_callback("retry", detail.item_id)),
                _button("🗑 حذف از صف / Drop", item_action_callback("drop", detail.item_id)),
            )
        )
    elif detail.status is ItemStatus.PENDING_APPROVAL:
        rows.append(
            (
                _button("✅ تأیید / Approve", item_action_callback("approve", detail.item_id)),
                _button("❌ رد / Reject", item_action_callback("reject", detail.item_id)),
            )
        )
    elif detail.status is ItemStatus.SENDING:
        lines.extend(
            [
                "",
                "هشدار: پست ممکن است قبلاً منتشر شده باشد؛ ارسال مجدد ممکن است پست "
                "تکراری بسازد. / Warning: the post may already be live; resend can duplicate it.",
            ]
        )
        rows.append(
            (
                _button(
                    "✅ ثبت ارسال‌شده / Mark sent",
                    item_action_callback("mark_sent", detail.item_id),
                ),
                _button("↻ ارسال مجدد / Resend", item_action_callback("resend", detail.item_id)),
            )
        )
    if detail.history_total_pages > 1:
        pagination: list[ButtonSpec] = []
        if detail.history_page > 0:
            pagination.append(
                _button(
                    "« قبلی / Prev",
                    item_callback(detail.item_id, detail.history_page - 1),
                )
            )
        pagination.append(
            _button(
                f"صفحه {detail.history_page + 1}/{detail.history_total_pages} / "
                f"Page {detail.history_page + 1}/{detail.history_total_pages}",
                MANAGER_NOOP_CALLBACK,
            )
        )
        if detail.history_page + 1 < detail.history_total_pages:
            pagination.append(
                _button(
                    "بعدی / Next »",
                    item_callback(detail.item_id, detail.history_page + 1),
                )
            )
        rows.append(tuple(pagination))
    back_view = {
        ItemStatus.FAILED: "failed",
        ItemStatus.PENDING_APPROVAL: "approvals",
        ItemStatus.SENDING: "sending",
    }.get(detail.status, "queue")
    rows.append(
        (
            _button("« بازگشت / Back", view_callback(back_view)),
            _button("منوی اصلی / Main menu", MANAGER_MENU_CALLBACK),
        )
    )
    return Screen(text="\n".join(lines), rows=tuple(rows))


def render_item_screen(detail: ItemDetail) -> Screen:
    return _render_operations_item(detail)


def render_confirm_screen(detail: ItemDetail, action: str, token: str) -> Screen:
    action_label = CONFIRM_ACTION_LABELS.get(action, action)
    warnings = {
        CONFIRM_DROP: "مورد ناموفق حذف و ردشده ثبت می‌شود. / The failed item is dropped and "
        "marked rejected.",
        CONFIRM_MARK_SENT: "فقط اگر پست قبلاً منتشر شده تأیید کنید؛ پیامی ارسال نمی‌شود. / "
        "Confirm only if the post is already live; no message is sent.",
        CONFIRM_RESEND: "هشدار: ممکن است پست قبلاً منتشر شده باشد و ارسال مجدد باعث پست تکراری "
        "شود. / WARNING: the original post may already be live; resending can create a "
        "duplicate post.",
    }
    lines = [
        "تأیید عملیات / Confirm action",
        "",
        f"عملیات / Action: {action_label}",
        f"مورد / Item: #{detail.item_id} — {detail.title}",
        f"وضعیت / Status: {detail.status.value} / {STATUS_LABELS_FA[detail.status]}",
        "",
        warnings.get(action, ""),
        "",
        "این تأییدیه یک‌بار مصرف است و پس از ۱۵ دقیقه منقضی می‌شود. / "
        "This confirmation is single-use and expires after 15 minutes.",
    ]
    rows = (
        (
            _button("✅ تأیید / Confirm", confirm_callback(token)),
            _button("« بازگشت / Back", cancel_confirm_callback(token)),
        ),
    )
    return Screen(text="\n".join(lines), rows=rows)


def render_screen(
    snapshot: ManagerSnapshot | None,
    view: str,
    page: int = 0,
) -> Screen:
    """Render one manager screen from a service snapshot (read-only/operations lists)."""
    if view == "menu":
        return render_menu()
    if view not in MANAGER_RENDERABLE_VIEW_KEYS:
        raise ValueError(f"unknown manager view: {view!r}")
    if snapshot is None:
        raise ValueError(f"view {view!r} requires a manager snapshot")
    if view == "status":
        return _render_status(snapshot)
    if view == "queue":
        return _render_queue(snapshot)
    if view == "sources":
        return _render_sources(snapshot, page)
    if view == "filters":
        return _render_filters(snapshot)
    if view == "ai":
        return _render_ai(snapshot)
    if view == "prompts":
        return _render_prompts(snapshot)
    if view == "publishing":
        return _render_publishing(snapshot)
    if view == "users":
        return _render_users(snapshot, page)
    if view == "stats":
        return _render_stats(snapshot)
    if view == "logs":
        return _render_logs(snapshot, page)
    if view == "failed":
        return _render_item_list(snapshot, "failed", snapshot.failed_items, page)
    if view == "approvals":
        return _render_item_list(snapshot, "approvals", snapshot.pending_approvals, page)
    if view == "sending":
        return _render_item_list(snapshot, "sending", snapshot.sending_items, page)
    if view == "controls":
        return _render_controls(snapshot)
    return _render_system(snapshot)
