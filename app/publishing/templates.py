"""Post/draft message templates and approval callback data helpers."""

from __future__ import annotations

from datetime import UTC, datetime

APPROVE_ACTION = "approve"
REJECT_ACTION = "reject"
APPROVE_PREFIX = f"{APPROVE_ACTION}:"
REJECT_PREFIX = f"{REJECT_ACTION}:"


def format_display_date(value: datetime) -> str:
    """Display a stored UTC timestamp (naive values are treated as UTC)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def format_post_message(
    *,
    title: str,
    summary: str | None,
    source_name: str,
    url: str,
    event_at: datetime,
) -> str:
    """Channel post text: Persian title/summary, source, date and link."""
    sections = [title.strip()]
    if summary and summary.strip():
        sections.append(summary.strip())
    metadata = "\n".join(
        (
            f"منبع: {source_name.strip()}",
            f"تاریخ: {format_display_date(event_at)}",
            f"لینک: {url}",
        )
    )
    sections.append(metadata)
    return "\n\n".join(sections)


def format_decision_text(text: str, *, approved: bool, decided_by: str) -> str:
    """Append the approval/rejection note shown on the decided draft message."""
    label = "✅ تأیید شد" if approved else "❌ رد شد"
    return f"{text}\n\n{label} — {decided_by}"


def approval_callback_data(action: str, item_id: int) -> str:
    if action not in (APPROVE_ACTION, REJECT_ACTION):
        raise ValueError(f"unknown approval action: {action!r}")
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        raise ValueError("item_id must be a positive integer")
    return f"{action}:{item_id}"


def parse_approval_callback(data: str | None) -> tuple[str, int] | None:
    """Parse `approve:<item_id>` / `reject:<item_id>`; return None if malformed."""
    if not isinstance(data, str):
        return None
    action, separator, raw_item_id = data.partition(":")
    if not separator or action not in (APPROVE_ACTION, REJECT_ACTION):
        return None
    if not raw_item_id.isdigit():
        return None
    item_id = int(raw_item_id)
    if item_id <= 0:
        return None
    return action, item_id
