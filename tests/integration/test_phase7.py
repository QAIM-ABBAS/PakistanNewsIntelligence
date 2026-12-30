"""Phase 7 admin alerts, cooldown state, delay report and report queries."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session, sessionmaker

from app.core.publishing import PublishingMode
from app.core.statuses import ItemStatus
from app.db.repositories import Repositories
from app.entrypoints.bot import run_bot_cycle
from app.monitoring import AlertPolicy, detect_alerts, send_admin_alerts
from app.publishing.fake import FakeAdminNotifier, FakeDraftNotifier, FakePublisher
from app.reporting import build_delay_report
from tests.integration.helpers import NOW, seed_item, seed_source

CHAT = "101"


def _set_source_success(
    session_factory: sessionmaker[Session], at: datetime, *, error: str | None = None
) -> None:
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        repos.sources.mark_success("fake-fa", at=at)
        if error is not None:
            repos.sources.mark_error("fake-fa", error)


def _add_output(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    tokens_in: int = 0,
    tokens_out: int = 0,
    created_at: datetime = NOW,
) -> None:
    with session_factory() as session, session.begin():
        Repositories.for_session(session).outputs.create(
            item_id=item_id,
            title_text="عنوان",
            body_text="خلاصه",
            model="fake-model",
            prompt_version="writing-v1",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            created_at=created_at,
        )


def test_source_silent_alert_respects_startup_grace_threshold_cooldown_and_recovery(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    policy = AlertPolicy(
        cooldown_seconds=3600,
        source_silent_seconds=7200,
        queue_max_items=1000,
        queue_max_age_seconds=1_000_000,
    )

    # Fresh source before its first fetch: no immediate startup alert.
    assert detect_alerts(session_factory, policy=policy, now=NOW) == []

    # Silenced beyond threshold -> one alert per cooldown.
    _set_source_success(session_factory, NOW - timedelta(hours=3), error="feed timeout")
    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["source_silent:fake-fa"]
    assert "Fake News" in alerts[0].text
    assert "feed timeout" in alerts[0].text

    notifier = FakeAdminNotifier()
    first = send_admin_alerts(session_factory, notifier, chat_ids=[CHAT], policy=policy, now=NOW)
    assert [outcome.sent for outcome in first] == [True]
    assert len(notifier.sent) == 1

    # Inside cooldown: no duplicate alert.
    assert (
        send_admin_alerts(
            session_factory,
            notifier,
            chat_ids=[CHAT],
            policy=policy,
            now=NOW + timedelta(minutes=10),
        )
        == []
    )
    assert len(notifier.sent) == 1

    # After cooldown: still stale -> alert again.
    later = NOW + timedelta(hours=1, seconds=1)
    second = send_admin_alerts(session_factory, notifier, chat_ids=[CHAT], policy=policy, now=later)
    assert [outcome.sent for outcome in second] == [True]
    assert len(notifier.sent) == 2

    # Recovery clears the active condition (even before cooldown expires).
    _set_source_success(session_factory, later)
    assert detect_alerts(session_factory, policy=policy, now=later) == []


def test_never_succeeded_source_with_error_alerts(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    with session_factory() as session, session.begin():
        Repositories.for_session(session).sources.mark_error("fake-fa", "HTTP 503")
    policy = AlertPolicy(queue_max_items=1000, queue_max_age_seconds=1_000_000)
    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["source_silent:fake-fa"]
    assert "never fetched successfully" in alerts[0].text
    assert "HTTP 503" in alerts[0].text


def test_items_failing_alert_threshold_and_window(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    old_failed = seed_item(
        session_factory,
        url="https://example.test/old-failed",
        status=ItemStatus.FAILED,
        fetched_at=NOW - timedelta(hours=2),
    )
    recent = seed_item(
        session_factory,
        url="https://example.test/recent-failed-1",
        status=ItemStatus.FAILED,
        fetched_at=NOW - timedelta(minutes=30),
    )
    policy = AlertPolicy(
        source_silent_seconds=1_000_000,
        items_failing_window_seconds=3600,
        items_failing_threshold=2,
        queue_max_items=1000,
        queue_max_age_seconds=1_000_000,
    )
    assert detect_alerts(session_factory, policy=policy, now=NOW) == []

    recent2 = seed_item(
        session_factory,
        url="https://example.test/recent-failed-2",
        status=ItemStatus.FAILED,
        fetched_at=NOW - timedelta(minutes=10),
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.get(recent2.id)
        assert item is not None
        item.last_error = "invalid AI JSON"
        session.flush()

    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["items_failing"]
    assert "2 item(s) failed" in alerts[0].text
    assert f"#{recent.id}" in alerts[0].text
    assert f"#{recent2.id}" in alerts[0].text
    assert f"#{old_failed.id}" not in alerts[0].text
    assert "invalid AI JSON" in alerts[0].text


def test_queue_growing_alert_by_count_and_oldest_age(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    seed_item(session_factory, url="https://example.test/q1", fetched_at=NOW)
    policy = AlertPolicy(
        source_silent_seconds=1_000_000,
        queue_max_items=2,
        queue_max_age_seconds=86400,
    )
    assert detect_alerts(session_factory, policy=policy, now=NOW) == []

    seed_item(
        session_factory,
        url="https://example.test/q2",
        status=ItemStatus.PENDING_APPROVAL,
        fetched_at=NOW - timedelta(hours=1),
    )
    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["queue_growing"]
    assert "2 active item(s)" in alerts[0].text


def test_queue_growing_alert_by_oldest_item_age(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    seed_item(
        session_factory,
        url="https://example.test/old-queue",
        status=ItemStatus.SELECTED,
        fetched_at=NOW - timedelta(hours=25),
    )
    # Terminal/side states do not count toward the active queue.
    seed_item(
        session_factory,
        url="https://example.test/old-published",
        status=ItemStatus.PUBLISHED,
        fetched_at=NOW - timedelta(days=10),
    )
    seed_item(
        session_factory,
        url="https://example.test/old-failed",
        status=ItemStatus.FAILED,
        fetched_at=NOW - timedelta(days=10),
    )
    policy = AlertPolicy(
        source_silent_seconds=1_000_000,
        items_failing_window_seconds=1,
        items_failing_threshold=1,
        queue_max_items=100,
        queue_max_age_seconds=86400,
    )
    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["queue_growing"]
    assert "1 active item(s)" in alerts[0].text


def test_spend_limit_alert_uses_utc_day_tokens_and_daily_key(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item1 = seed_item(session_factory, url="https://example.test/spend-1")
    # 5M input tokens * $0.20/1M = $1.00 (default daily limit).
    _add_output(session_factory, item1.id, tokens_in=5_000_000, created_at=NOW)
    policy = AlertPolicy(
        source_silent_seconds=1_000_000,
        queue_max_items=1000,
        queue_max_age_seconds=1_000_000,
        daily_spend_limit_usd=Decimal("1.00"),
        input_price_per_million_usd=Decimal("0.20"),
        output_price_per_million_usd=Decimal("0.60"),
    )
    alerts = detect_alerts(session_factory, policy=policy, now=NOW)
    assert [alert.key for alert in alerts] == ["spend_limit_reached:2026-12-27"]
    assert "$1.000000" in alerts[0].text

    notifier = FakeAdminNotifier()
    first = send_admin_alerts(session_factory, notifier, chat_ids=[CHAT], policy=policy, now=NOW)
    assert [outcome.sent for outcome in first] == [True]

    # Next UTC day has no recorded spend yet: condition clears.
    next_day = NOW + timedelta(days=1)
    assert detect_alerts(session_factory, policy=policy, now=next_day) == []

    # Reaching the cap on the new day alerts under a new date key even if cooldown is long.
    item2 = seed_item(session_factory, url="https://example.test/spend-2")
    _add_output(session_factory, item2.id, tokens_in=5_000_000, created_at=next_day)
    alerts2 = detect_alerts(session_factory, policy=policy, now=next_day)
    assert [alert.key for alert in alerts2] == ["spend_limit_reached:2026-12-28"]
    second = send_admin_alerts(
        session_factory, notifier, chat_ids=[CHAT], policy=policy, now=next_day
    )
    assert [outcome.sent for outcome in second] == [True]
    assert len(notifier.sent) == 2


def test_alert_cooldown_is_per_chat_and_failed_chat_retries(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    seed_item(session_factory, url="https://example.test/q1", fetched_at=NOW)
    seed_item(session_factory, url="https://example.test/q2", fetched_at=NOW)
    policy = AlertPolicy(
        source_silent_seconds=1_000_000,
        queue_max_items=2,
        queue_max_age_seconds=1_000_000,
    )
    notifier = FakeAdminNotifier(fail_chat_ids={"102"})
    first = send_admin_alerts(
        session_factory, notifier, chat_ids=["101", "102"], policy=policy, now=NOW
    )
    assert [(o.chat_id, o.sent) for o in first] == [("101", True), ("102", False)]
    assert first[1].error is not None

    # 101 is in cooldown, 102 failed and must be retried immediately.
    notifier.fail_chat_ids.clear()
    second = send_admin_alerts(
        session_factory,
        notifier,
        chat_ids=["101", "102"],
        policy=policy,
        now=NOW + timedelta(minutes=1),
    )
    assert [(o.chat_id, o.sent) for o in second] == [("102", True)]
    assert [sent.chat_id for sent in notifier.sent] == ["101", "102"]


def test_bot_cycle_sends_admin_alerts_when_configured(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    _set_source_success(session_factory, NOW - timedelta(hours=3))
    admin_notifier = FakeAdminNotifier()
    result = run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=FakeDraftNotifier(),
        mode=PublishingMode.APPROVAL,
        channel="test-channel",
        approver_ids=(101,),
        admin_notifier=admin_notifier,
        admin_chat_ids=[CHAT],
        alert_policy=AlertPolicy(
            cooldown_seconds=3600,
            source_silent_seconds=7200,
            queue_max_items=1000,
            queue_max_age_seconds=1_000_000,
        ),
        now=NOW,
    )
    assert [outcome.alert_key for outcome in result.alerts] == ["source_silent:fake-fa"]
    assert result.alerts[0].sent is True
    assert len(admin_notifier.sent) == 1
    assert admin_notifier.sent[0].chat_id == CHAT
    assert "Source silent" in admin_notifier.sent[0].text


def test_delay_report_measures_fetched_at_to_sent_at_and_filters_since(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    first_fetched = NOW - timedelta(hours=2)
    second_fetched = NOW - timedelta(hours=1, minutes=30)
    first = seed_item(session_factory, url="https://example.test/delay-1", fetched_at=first_fetched)
    second = seed_item(
        session_factory, url="https://example.test/delay-2", fetched_at=second_fetched
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        for item, delay_minutes, sent_at in (
            (first, 10, first_fetched + timedelta(minutes=10)),
            (second, 30, second_fetched + timedelta(minutes=30)),
        ):
            output = repos.outputs.create(
                item_id=item.id,
                title_text="عنوان",
                body_text="خلاصه",
                model="fake-model",
                prompt_version="writing-v1",
                created_at=sent_at,
            )
            publication = repos.publications.create_placeholder(
                output_id=output.id, channel="test-channel", approved_by="101"
            )
            repos.publications.mark_sent(publication, message_id=f"msg-{item.id}", sent_at=sent_at)
            assert delay_minutes > 0

    report = build_delay_report(session_factory)
    assert report.count == 2
    assert report.min_seconds == 600.0
    assert report.median_seconds == 1200.0
    assert report.mean_seconds == 1200.0
    assert report.p95_seconds == 1800.0
    assert report.max_seconds == 1800.0

    recent = build_delay_report(session_factory, since=NOW - timedelta(minutes=90))
    assert recent.count == 1
    assert recent.max_seconds == 1800.0
    assert recent.min_seconds == 1800.0
