"""URL normalization and source-site URL quirks.

Canonical URLs are the deduplication key (`items.canonical_url` is unique), so
normalization must be deterministic and idempotent:

- lowercase scheme and host, drop default ports and credentials, drop fragments
- percent-encode non-ASCII path characters (e.g. IRIB News links) and normalize
  existing percent escapes to uppercase hex
- remove tracking query parameters and sort the rest
- drop a trailing slash on non-root paths
- unwrap safe Google News `url=`/`q=` redirect links; opaque Google News
  article tokens are kept as-is (resolving them needs JavaScript, which is
  disallowed for the excluded Google News source)
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

TRACKING_QUERY_PARAMS = frozenset(
    {
        "_ga",
        "_gl",
        "at_campaign",
        "at_medium",
        "at_source",
        "cmpid",
        "dclid",
        "fbclid",
        "gbraid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "mkt_tok",
        "msclkid",
        "oc",
        "oly_anon_id",
        "oly_enc_id",
        "rb_clickid",
        "ref",
        "ref_src",
        "ref_url",
        "s_cid",
        "scm",
        "spm",
        "twclid",
        "vero_id",
        "wbraid",
        "xtor",
        "yclid",
    }
)
TRACKING_QUERY_PREFIXES = ("utm_",)

_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PERCENT_ESCAPE_RE = re.compile(r"%([0-9A-Fa-f]{2})")
# Characters allowed raw in a path; everything else (including Persian letters)
# is percent-encoded with UTF-8. '%' is kept so existing escapes survive.
_PATH_SAFE = "/:@!$&'()*+,;=-._~%"
_MAX_GOOGLE_NEWS_UNWRAPS = 3


class InvalidURL(ValueError):
    """The string is not a usable absolute http(s) article URL."""


def is_google_news_url(url: str) -> bool:
    """True for any `news.google.<tld>` URL (Google News is excluded for now)."""
    try:
        host = (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host.startswith("news.google.")


def _google_news_target(query: str) -> str | None:
    """Return the target of a legacy `?url=` / `?q=` Google News redirect."""
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.lower() in {"url", "q"} and value.lower().startswith(("http://", "https://")):
            return value
    return None


def _normalize_path(path: str) -> str:
    def _unescape_unreserved(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        if char in _UNRESERVED:
            return char
        return "%" + match.group(1).upper()

    normalized = _PERCENT_ESCAPE_RE.sub(_unescape_unreserved, path)
    normalized = quote(normalized, safe=_PATH_SAFE)
    if not normalized:
        return "/"
    if len(normalized) > 1 and normalized.endswith("/"):
        normalized = normalized.rstrip("/") or "/"
    return normalized


def _normalize_host(hostname: str) -> str:
    host = hostname.rstrip(".").lower()
    if ":" in host:  # IPv6 literal; urlunsplit needs brackets around it
        return f"[{host}]"
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise InvalidURL(f"invalid hostname {hostname!r}") from exc


def _is_tracking_param(name: str) -> bool:
    lowered = name.lower()
    return lowered in TRACKING_QUERY_PARAMS or lowered.startswith(TRACKING_QUERY_PREFIXES)


def _normalize_query(query: str) -> str:
    pairs = [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=True)
        if not _is_tracking_param(key)
    ]
    pairs.sort()
    return urlencode(pairs, doseq=True)


def normalize_url(raw: str, *, _depth: int = 0) -> str:
    """Return the canonical form of an article URL. Raises InvalidURL."""
    if not isinstance(raw, str):
        raise InvalidURL("URL must be a string")
    text = raw.strip()
    if not text:
        raise InvalidURL("URL is empty")

    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise InvalidURL(f"invalid URL {raw!r}: {exc}") from exc

    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise InvalidURL(f"URL must use http or https: {raw!r}")
    if parts.username is not None or parts.password is not None:
        raise InvalidURL(f"URL must not contain credentials: {raw!r}")
    try:
        hostname = parts.hostname
    except ValueError as exc:
        raise InvalidURL(f"invalid host in URL {raw!r}: {exc}") from exc
    if not hostname:
        raise InvalidURL(f"URL has no host: {raw!r}")

    host = _normalize_host(hostname)
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidURL(f"invalid port in URL {raw!r}: {exc}") from exc
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host if port is None or default_port else f"{host}:{port}"

    if is_google_news_url(raw) and _depth < _MAX_GOOGLE_NEWS_UNWRAPS:
        target = _google_news_target(parts.query)
        if target is not None:
            return normalize_url(target, _depth=_depth + 1)

    path = _normalize_path(parts.path)
    query = _normalize_query(parts.query)
    return urlunsplit((scheme, netloc, path, query, ""))
