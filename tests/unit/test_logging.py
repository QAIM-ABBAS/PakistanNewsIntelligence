"""Unit tests for UTC logging setup."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.core.logging import UTCFormatter, configure_logging


def test_utc_formatter_prints_utc_with_z_suffix() -> None:
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello", None, None)
    record.created = datetime(2026, 12, 27, 12, 30, 15, 250000, tzinfo=UTC).timestamp()
    formatted = UTCFormatter("%(asctime)s %(message)s").format(record)
    assert formatted == "2026-12-27T12:30:15.250Z hello"


def test_configure_logging_is_idempotent_and_sets_level() -> None:
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    try:
        configure_logging("debug")
        configure_logging("INFO")
        assert root.level == logging.INFO
        assert len(root.handlers) == 1
        handler = root.handlers[0]
        assert isinstance(handler.formatter, UTCFormatter)
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in old_handlers:
            root.addHandler(handler)
        root.setLevel(old_level)
