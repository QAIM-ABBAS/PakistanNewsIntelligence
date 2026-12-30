"""Phase 7 operations report: fetched_at -> sent_at delay statistics and CLI."""

from __future__ import annotations

import argparse
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.db.session import make_engine, make_session_factory


@dataclass(frozen=True, slots=True)
class DelayReport:
    count: int
    min_seconds: float | None = None
    median_seconds: float | None = None
    mean_seconds: float | None = None
    p95_seconds: float | None = None
    max_seconds: float | None = None


def _percentile(sorted_values: list[float], fraction: float) -> float:
    index = max(0, min(len(sorted_values) - 1, math.ceil(fraction * len(sorted_values)) - 1))
    return sorted_values[index]


def build_delay_report(
    session_factory: sessionmaker[Session],
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> DelayReport:
    """Measure fetched_at -> sent_at for confirmed publications in the optional time range."""
    with session_factory() as session:
        rows = Repositories.for_session(session).publications.list_sent_delays(
            since=since, until=until
        )
    delays = sorted(
        max(0.0, (sent_at - fetched_at).total_seconds()) for _, fetched_at, sent_at in rows
    )
    if not delays:
        return DelayReport(count=0)
    return DelayReport(
        count=len(delays),
        min_seconds=delays[0],
        median_seconds=float(statistics.median(delays)),
        mean_seconds=float(statistics.fmean(delays)),
        p95_seconds=_percentile(delays, 0.95),
        max_seconds=delays[-1],
    )


def _format_minutes(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    return f"{seconds / 60:.2f} min"


def format_delay_report(report: DelayReport) -> str:
    lines = [f"Delay report (fetched_at -> sent_at): {report.count} sent item(s)"]
    if report.count == 0:
        lines.append("No sent items in range.")
        return "\n".join(lines)
    lines.extend(
        [
            f"min: {_format_minutes(report.min_seconds)}",
            f"median: {_format_minutes(report.median_seconds)}",
            f"mean: {_format_minutes(report.mean_seconds)}",
            f"p95: {_format_minutes(report.p95_seconds)}",
            f"max: {_format_minutes(report.max_seconds)}",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report fetched_at -> sent_at delay statistics.")
    parser.add_argument(
        "--days",
        type=float,
        default=None,
        help="Only include items sent in the last N days (UTC); default: all sent items",
    )
    args = parser.parse_args(argv)
    if args.days is not None and args.days <= 0:
        parser.error("--days must be > 0")

    settings = Settings()
    configure_logging(settings.log_level)
    since = utcnow() - timedelta(days=args.days) if args.days is not None else None
    engine = make_engine(settings.database_url)
    try:
        report = build_delay_report(make_session_factory(engine), since=since)
    finally:
        engine.dispose()
    print(format_delay_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
