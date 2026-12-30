"""Phase M2 bilingual (Persian + English) read-only manager bot screens."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.statuses import ItemStatus
from app.manager_service import ManagerSnapshot, ProcessHealth

MANAGER_CALLBACK_PREFIX = "mgr:"
MANAGER_MENU_CALLBACK = "mgr:menu"
MANAGER_NOOP_CALLBACK = "mgr:noop"
MANAGER_VIEW_PREFIX = "mgr:view:"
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


@dataclass(frozen=True, slots=True)
class ButtonSpec:
    text: str
    callback_data: str


@dataclass(frozen=True, slots=True)
class Screen:
    text: str
    rows: tuple[tuple[ButtonSpec, ...], ...]


def view_callback(view: str, page: int = 0) -> str:
    if view not in MANAGER_VIEW_KEYS:
        raise ValueError(f"unknown manager view: {view!r}")
    if page < 0:
        raise ValueError("page must be >= 0")
    return f"{MANAGER_VIEW_PREFIX}{view}:{page}"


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
    if view not in MANAGER_VIEW_KEYS or not raw_page.isdigit():
        return None
    return view, int(raw_page)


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


def _screen(
    view: str,
    text: str,
    *,
    page: int = 0,
    total_pages: int = 1,
) -> Screen:
    return Screen(
        text=text,
        rows=tuple(_navigation_rows(view, page, total_pages)),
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
    lines.extend(
        [
            "",
            f"صف فعال / Active queue: {snapshot.active_queue_count}",
            f"در حال ارسال / Sending: {snapshot.count_for(ItemStatus.SENDING)}",
            f"ناموفق / Failed: {snapshot.count_for(ItemStatus.FAILED)}",
            f"پست‌های امروز / Today's posts: {today.posts}",
            f"هزینه امروز / Today's spend: ${today.estimated_cost_usd:.6f}",
            f"سقف امروز / Daily limit: ${today.daily_spend_limit_usd:.6f}",
        ]
    )
    return _screen("status", "\n".join(lines))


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
    return _screen("queue", "\n".join(lines))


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


def render_screen(
    snapshot: ManagerSnapshot | None,
    view: str,
    page: int = 0,
) -> Screen:
    """Render one read-only manager screen from a service snapshot."""
    if view == "menu":
        return render_menu()
    if view not in MANAGER_VIEW_KEYS:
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
    return _render_system(snapshot)
