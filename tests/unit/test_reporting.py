"""Unit tests for the Phase 7 delay report formatter."""

from __future__ import annotations

from app.reporting import DelayReport, format_delay_report


def test_format_delay_report_prints_minutes_and_empty_message() -> None:
    empty = format_delay_report(DelayReport(count=0))
    assert empty == (
        "Delay report (fetched_at -> sent_at): 0 sent item(s)\nNo sent items in range."
    )

    text = format_delay_report(
        DelayReport(
            count=4,
            min_seconds=120.0,
            median_seconds=300.0,
            mean_seconds=360.0,
            p95_seconds=600.0,
            max_seconds=900.0,
        )
    )
    assert text == (
        "Delay report (fetched_at -> sent_at): 4 sent item(s)\n"
        "min: 2.00 min\n"
        "median: 5.00 min\n"
        "mean: 6.00 min\n"
        "p95: 10.00 min\n"
        "max: 15.00 min"
    )
