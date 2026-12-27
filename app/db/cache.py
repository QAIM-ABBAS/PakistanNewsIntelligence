"""Persistent decode caches backed by PostgreSQL (via repositories)."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from app.db.models import utcnow
from app.db.repositories import Repositories
from app.sources.google_news import CachedDecode


class GoogleNewsLinkCache:
    """Database-backed cache for Google News wrapper decodes.

    Every attempt (success or failure) is stored once, keyed by the normalized
    wrapper URL, so repeated fetches never decode the same link again.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get(self, google_url: str) -> CachedDecode | None:
        with self._session_factory() as session:
            row = Repositories.for_session(session).google_news_links.get(google_url)
            if row is None:
                return None
            return CachedDecode(decoded_url=row.decoded_url, error=row.error)

    def put(self, google_url: str, *, decoded_url: str | None, error: str | None) -> None:
        with self._session_factory() as session, session.begin():
            Repositories.for_session(session).google_news_links.record(
                google_url=google_url,
                decoded_url=decoded_url,
                error=error,
                checked_at=utcnow(),
            )
