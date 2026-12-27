"""Logging setup shared by all entrypoints and scripts."""

from __future__ import annotations

import logging
import re
import sys
from datetime import UTC, datetime

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
# Telegram Bot API URLs embed the bot token as `/bot<token>/<method>`.
TELEGRAM_BOT_URL_RE = re.compile(r"/bot[^/\s\"']+")


class SecretRedactingFilter(logging.Filter):
    """Redact Telegram bot tokens from log messages before they are written."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = TELEGRAM_BOT_URL_RE.sub("/bot<redacted>", message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


class UTCFormatter(logging.Formatter):
    """Formatter that always prints UTC timestamps (times are stored in UTC)."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        created = datetime.fromtimestamp(record.created, tz=UTC)
        return created.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging to stdout in UTC. Safe to call more than once."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(UTCFormatter(LOG_FORMAT))
    handler.addFilter(SecretRedactingFilter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())
    # httpx logs every request URL at INFO, which would include the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
