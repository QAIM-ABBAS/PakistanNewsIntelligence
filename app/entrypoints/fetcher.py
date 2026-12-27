"""Fetcher process entrypoint (RSS collection arrives in Phase 2)."""

from __future__ import annotations

import logging

from sqlalchemy import Engine

from app.core.settings import Settings
from app.entrypoints.common import run_skeleton
from app.sources.config import enabled_sources, load_sources_config


def _log_sources(log: logging.Logger, settings: Settings, _engine: Engine) -> None:
    configs = load_sources_config(settings.sources_config_path)
    enabled = enabled_sources(configs)
    disabled = [config.id for config in configs if not config.enabled]
    suffix = f"; disabled: {', '.join(disabled)}" if disabled else ""
    log.info(
        "sources config: %d configured, %d enabled (%s)%s",
        len(configs),
        len(enabled),
        ", ".join(config.id for config in enabled),
        suffix,
    )


def main() -> None:
    run_skeleton("fetcher", on_ready=_log_sources)


if __name__ == "__main__":
    main()
