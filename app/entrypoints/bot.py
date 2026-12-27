"""Approval bot process entrypoint (Telegram wiring arrives in Phase 6)."""

from __future__ import annotations

from app.entrypoints.common import run_skeleton


def main() -> None:
    run_skeleton("bot")


if __name__ == "__main__":
    main()
