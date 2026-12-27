#!/usr/bin/env python3
"""Phase 0: source check for the Pakistan news agent.

Stdlib-only probe. For every candidate source it answers:

* Does the feed URL respond, and is it a parseable RSS/Atom feed?
* How much text does the feed itself carry (headline only, summary, full text)?
* Does a sample article link resolve to the publisher, and is article text there?
* What blocks are seen (HTTP errors, JS challenges, paywalls, geo/VPN blocks)?
* What do robots.txt and the terms page say?

Usage (from the repo root, on the machine whose network you want to test):

    python scripts/phase0_source_check.py --out docs/phase-0-source-check.json

Run it again from the target VPS in Phase 7 (or earlier) and compare.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote, urlsplit

TIMEOUT_S = 25
MAX_BYTES = 1_500_000
POLITE_DELAY_S = 1.0  # pause between article fetches on the same host

# A plain desktop browser UA. Some publishers reject non-browser UAs outright,
# which would hide the real answer (can we read the page or not?).
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
ACCEPT_FEED = (
    "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.7"
)
ACCEPT_HTML = "text/html, application/xhtml+xml, application/xml;q=0.9, */*;q=0.8"

GOOGLE_NEWS_FA = (
    "https://news.google.com/rss/search?q=%D9%BE%D8%A7%DA%A9%D8%B3%D8%AA%D8%A7%D9%86"
    "&hl=fa&gl=IR&ceid=IR:fa"
)
GOOGLE_NEWS_EN = "https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en"

# Candidate sources (agreed with the owner on 2026-12-26).
# `probe_articles` = how many of the newest feed items to fetch as pages.
SOURCES = [
    {
        "id": "khabarfarsi",
        "name": "Khabarfarsi (خبرفارسی)",
        "language": "fa",
        "robots_url": "https://khabarfarsi.com/robots.txt",
        "terms": [
            ("about", "https://khabarfarsi.com/about"),
            ("privacy", "https://khabarfarsi.com/privacy_policy"),
        ],
        "feeds": [
            {"label": "top stories", "url": "https://khabarfarsi.com/rss/top", "probe_articles": 3},
        ],
    },
    {
        "id": "google-news-fa",
        "name": "Google News (fa query: پاکستان)",
        "language": "fa",
        "robots_url": "https://news.google.com/robots.txt",
        "terms": [("Google terms", "https://policies.google.com/terms")],
        "feeds": [
            {"label": "search: پاکستان", "url": GOOGLE_NEWS_FA, "probe_articles": 3},
        ],
    },
    {
        "id": "google-news-en",
        "name": "Google News (en query: Pakistan)",
        "language": "en",
        "robots_url": "https://news.google.com/robots.txt",
        "terms": [("Google terms", "https://policies.google.com/terms")],
        "feeds": [
            {"label": "search: Pakistan", "url": GOOGLE_NEWS_EN, "probe_articles": 3},
        ],
    },
    {
        "id": "dawn",
        "name": "Dawn",
        "language": "en",
        "robots_url": "https://www.dawn.com/robots.txt",
        "terms": [("terms", "https://www.dawn.com/terms")],
        "feeds": [
            {"label": "home", "url": "https://www.dawn.com/feeds/home", "probe_articles": 2},
            {"label": "world", "url": "https://www.dawn.com/feeds/world", "probe_articles": 0},
        ],
    },
    {
        "id": "bbc-en",
        "name": "BBC News (English)",
        "language": "en",
        "robots_url": "https://feeds.bbci.co.uk/robots.txt",
        "terms": [("terms", "https://www.bbc.com/terms")],
        "feeds": [
            {
                "label": "world/asia",
                "url": "https://feeds.bbci.co.uk/news/world/asia/rss.xml",
                "probe_articles": 2,
            },
            {
                "label": "world",
                "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
                "probe_articles": 0,
            },
        ],
    },
    {
        "id": "bbc-fa",
        "name": "BBC Persian",
        "language": "fa",
        "robots_url": "https://feeds.bbci.co.uk/robots.txt",
        "terms": [("terms", "https://www.bbc.com/terms")],
        "feeds": [
            {
                "label": "all",
                "url": "https://feeds.bbci.co.uk/persian/rss.xml",
                "probe_articles": 2,
            },
        ],
    },
    {
        "id": "bbc-ur",
        "name": "BBC Urdu",
        "language": "ur",
        "robots_url": "https://feeds.bbci.co.uk/robots.txt",
        "terms": [("terms", "https://www.bbc.com/terms")],
        "feeds": [
            {"label": "all", "url": "https://feeds.bbci.co.uk/urdu/rss.xml", "probe_articles": 2},
        ],
    },
    {
        "id": "aljazeera-en",
        "name": "Al Jazeera English",
        "language": "en",
        "robots_url": "https://www.aljazeera.com/robots.txt",
        "terms": [("terms", "https://www.aljazeera.com/terms-and-conditions/")],
        "feeds": [
            {
                "label": "all",
                "url": "https://www.aljazeera.com/xml/rss/all.xml",
                "probe_articles": 2,
            },
        ],
    },
    {
        "id": "irna-fa",
        "name": "IRNA (fa)",
        "language": "fa",
        "robots_url": "https://www.irna.ir/robots.txt",
        "terms": [("rss page", "https://www.irna.ir/fa/rss")],
        "feeds": [
            {"label": "all", "url": "https://www.irna.ir/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "irna-en",
        "name": "IRNA English",
        "language": "en",
        "robots_url": "https://en.irna.ir/robots.txt",
        "terms": [("rss page", "https://en.irna.ir/rss")],
        "feeds": [
            {"label": "all", "url": "https://en.irna.ir/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "isna-fa",
        "name": "ISNA (fa)",
        "language": "fa",
        "robots_url": "https://www.isna.ir/robots.txt",
        "terms": [("rss page", "https://www.isna.ir/fa/rss")],
        "feeds": [
            {"label": "all", "url": "https://www.isna.ir/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "isna-en",
        "name": "ISNA English",
        "language": "en",
        "robots_url": "https://en.isna.ir/robots.txt",
        "terms": [("rss page", "https://en.isna.ir/rss")],
        "feeds": [
            {"label": "all", "url": "https://en.isna.ir/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "mehr-fa",
        "name": "Mehr News (fa)",
        "language": "fa",
        "robots_url": "https://www.mehrnews.com/robots.txt",
        "terms": [("rss help", "https://www.mehrnews.com/rss-help")],
        "feeds": [
            {"label": "all", "url": "https://www.mehrnews.com/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "mehr-en",
        "name": "Mehr News English",
        "language": "en",
        "robots_url": "https://en.mehrnews.com/robots.txt",
        "terms": [("rss help", "https://en.mehrnews.com/rss-help")],
        "feeds": [
            {"label": "all", "url": "https://en.mehrnews.com/rss", "probe_articles": 2},
        ],
    },
    {
        "id": "tasnim-fa",
        "name": "Tasnim (fa, via tasnimnews.ir)",
        "language": "fa",
        "robots_url": "https://www.tasnimnews.ir/robots.txt",
        "terms": [("rss page", "https://www.tasnimnews.ir/fa/rss")],
        "feeds": [
            {
                "label": "top stories",
                "url": "https://www.tasnimnews.ir/fa/rss/feed/0/0/8/1/TopStories",
                "probe_articles": 2,
            },
        ],
    },
    {
        "id": "tasnim-en",
        "name": "Tasnim English (via tasnimnews.ir)",
        "language": "en",
        "robots_url": "https://www.tasnimnews.ir/robots.txt",
        "terms": [("rss page", "https://www.tasnimnews.ir/en/rss")],
        "feeds": [
            {
                "label": "top stories",
                "url": "https://www.tasnimnews.ir/en/rss/feed/0/0/8/1/TopStories",
                "probe_articles": 2,
            },
        ],
    },
    {
        "id": "tasnim-com",
        "name": "Tasnim (main domain tasnimnews.com)",
        "language": "fa",
        "robots_url": None,
        "terms": [],
        "feeds": [
            {"label": "fa rss", "url": "https://www.tasnimnews.com/fa/rss", "probe_articles": 0},
            {"label": "en rss", "url": "https://www.tasnimnews.com/en/rss", "probe_articles": 0},
        ],
    },
    {
        "id": "fars-fa",
        "name": "Fars News (fa)",
        "language": "fa",
        "robots_url": "https://farsnews.ir/robots.txt",
        "terms": [],
        "feeds": [
            {"label": "rss (apex)", "url": "https://farsnews.ir/rss", "probe_articles": 0},
            {"label": "rss (www)", "url": "https://www.farsnews.ir/rss", "probe_articles": 0},
        ],
    },
    {
        "id": "fars-en",
        "name": "Fars News English",
        "language": "en",
        "robots_url": None,
        "terms": [],
        "feeds": [
            {"label": "rss", "url": "https://english.farsnews.ir/rss", "probe_articles": 0},
        ],
    },
    {
        "id": "irib-news",
        "name": "IRIB News (fa)",
        "language": "fa",
        "robots_url": "https://www.irib-news.ir/robots.txt",
        "terms": [("rss list", "https://www.irib-news.ir/fa/rss")],
        "feeds": [
            {
                "label": "all news",
                "url": "https://www.irib-news.ir/fa/rss/allnews",
                "probe_articles": 2,
            },
        ],
    },
    {
        "id": "khabaronline",
        "name": "Khabar Online (fa)",
        "language": "fa",
        "robots_url": "https://www.khabaronline.ir/robots.txt",
        "terms": [("rss help", "https://www.khabaronline.ir/rss-help")],
        "feeds": [
            {"label": "all", "url": "https://www.khabaronline.ir/feeds/", "probe_articles": 2},
        ],
    },
]

# Marker phrases seen on blocked / paywalled / JS-only pages (lower-case).
BLOCK_PATTERNS = [
    ("cloudflare_challenge", r"just a moment|cf-chl|checking your browser|attention required"),
    ("captcha", r"captcha|are you a robot|verify you are human"),
    (
        "js_required",
        r"enable javascript|javascript is required|turn on javascript|transferring to the website",
    ),
    ("access_denied", r"access denied|403 forbidden|you don.t have permission"),
    (
        "paywall",
        r"subscribe to (continue|read)|subscribers? only|for subscribers|already a subscriber|"
        r"to continue reading|create a free account|register to (continue|read)|"
        r"sign in to (continue|read)|premium content|paid content|مشترکین|اشتراک ویژه",
    ),
]
BLOCKING_KINDS = {"cloudflare_challenge", "captcha", "js_required", "access_denied", "paywall"}

TERMS_KEYWORDS = [
    "reproduce",
    "redistribute",
    "republish",
    "scrape",
    "crawl",
    "automated",
    "commercial",
    "non-commercial",
    "written permission",
    "copyright",
]

_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=ssl.create_default_context()),
)

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|svg|template)\b[^>]*>.*?</\1\s*>", re.I | re.S
)
P_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)
ARTICLE_RE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.I | re.S)


# --------------------------------------------------------------------------- http


def http_get(url: str, accept: str = ACCEPT_HTML, timeout: int = TIMEOUT_S) -> dict:
    """GET a URL, never raise. Returns a dict; `body` (bytes) is internal."""
    t0 = time.monotonic()
    out = {
        "url": url,
        "status": None,
        "final_url": None,
        "content_type": "",
        "bytes": 0,
        "elapsed_s": 0.0,
        "error": None,
    }
    # Some feeds (IRIB) carry raw Persian characters in item URLs; urllib/http.client
    # needs the request target to be ASCII.
    request_url = quote(url, safe=":/?#[]@!$&'()*+,;=%")
    req = urllib.request.Request(
        request_url,
        headers={"User-Agent": UA, "Accept": accept, "Accept-Language": "en-US,en;q=0.9,fa;q=0.8"},
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES)
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            out.update(
                status=resp.status,
                final_url=resp.geturl(),
                content_type=(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower(),
                bytes=len(raw),
                body=raw,
            )
    except urllib.error.HTTPError as exc:
        out.update(
            status=exc.code,
            final_url=exc.geturl(),
            content_type=(exc.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if exc.headers
            else "",
            error=f"HTTP {exc.code} {exc.reason}",
        )
    except Exception as exc:  # noqa: BLE001 - probe must never crash on one source
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["elapsed_s"] = round(time.monotonic() - t0, 2)
    return out


def public(res: dict) -> dict:
    return {k: v for k, v in res.items() if k != "body"}


def decode_body(res: dict) -> str:
    raw = res.get("body") or b""
    for enc in ("utf-8-sig", "windows-1256"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


# --------------------------------------------------------------------------- text


def html_to_text(fragment: str | None) -> str:
    return WS_RE.sub(" ", unescape(TAG_RE.sub(" ", fragment or ""))).strip()


def parse_datetime_utc(value: str) -> str | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- feed


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(xml_text: str) -> list[dict]:
    """Parse RSS 2.0 / Atom entries. Raises ET.ParseError / ValueError."""
    text = xml_text.lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        raise ValueError("response is not XML")
    root = ET.fromstring(text)
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError(f"not an RSS/Atom feed (root element: {_local(root.tag)})")
    entries = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        e = {
            "title": "",
            "link": "",
            "summary": "",
            "content": "",
            "published": "",
            "source": "",
            "source_url": "",
        }
        atom_links: list[str] = []
        for ch in list(el):
            name = _local(ch.tag)
            txt = (ch.text or "").strip()
            if name == "title":
                e["title"] = WS_RE.sub(" ", txt)
            elif name == "link":
                href = ch.attrib.get("href")
                if href:
                    rel = ch.attrib.get("rel", "alternate")
                    if rel == "alternate":
                        atom_links.insert(0, href)
                    elif rel in ("", "self"):
                        atom_links.append(href)
                elif txt:
                    e["link"] = txt
            elif name in ("description", "summary"):
                e["summary"] = txt
            elif name == "encoded":
                e["content"] = txt
            elif name == "content" and txt:
                # Atom <content> carries text; MRSS <media:content url="..."> does not.
                e["content"] = txt
            elif name in ("pubdate", "published", "updated", "date"):
                if not e["published"]:
                    e["published"] = txt
            elif name == "source":
                e["source"] = WS_RE.sub(" ", txt)
                e["source_url"] = ch.attrib.get("url", "")
            elif (
                name == "guid"
                and not e["link"]
                and ch.attrib.get("ispermalink", "true").lower() == "true"
            ):
                e["link"] = txt
        if not e["link"] and atom_links:
            e["link"] = atom_links[0]
        e["title_text"] = html_to_text(e["title"])
        e["summary_text_len"] = len(html_to_text(e["summary"]))
        e["content_text_len"] = len(html_to_text(e["content"]))
        entries.append(e)
    return entries


def feed_stats(entries: list[dict]) -> dict:
    texts = [max(e["content_text_len"], e["summary_text_len"]) for e in entries]
    median = int(statistics.median(texts)) if texts else 0
    if median >= 800:
        kind = "full"
    elif median >= 120:
        kind = "summary"
    else:
        kind = "headline/short"
    dates = [parse_datetime_utc(e["published"]) for e in entries]
    dates = [d for d in dates if d]
    publishers = Counter(e["source"] for e in entries if e["source"])
    return {
        "items_count": len(entries),
        "items_with_content_encoded": sum(1 for e in entries if e["content_text_len"] > 0),
        "median_text_len": median,
        "max_text_len": max(texts) if texts else 0,
        "feed_text_kind": kind,
        "newest_published": max(dates) if dates else None,
        "oldest_published": min(dates) if dates else None,
        "publishers_top": dict(publishers.most_common(10)) if publishers else {},
        "samples": [
            {
                "title": e["title_text"][:120],
                "link": e["link"],
                "text_len": max(e["content_text_len"], e["summary_text_len"]),
            }
            for e in entries[:5]
        ],
    }


# --------------------------------------------------------------------------- pages


def analyse_html(html: str) -> dict:
    m = ARTICLE_RE.search(html)
    scope = m.group(1) if m else html
    cleaned = SCRIPT_STYLE_RE.sub(" ", scope)
    paras = [html_to_text(p) for p in P_RE.findall(cleaned)]
    paras = [p for p in paras if p]
    visible = html_to_text(cleaned)
    low = visible.lower()
    markers = [name for name, pat in BLOCK_PATTERNS if re.search(pat, low)]
    return {
        "p_count": len(paras),
        "p_text_len": sum(len(p) for p in paras),
        "visible_text_len": len(visible),
        "markers": markers,
        "text_start": visible[:160],
    }


def probe_article(url: str) -> dict:
    res = http_get(url, ACCEPT_HTML)
    out = public(res)
    out.update(
        resolver_host=urlsplit(res["final_url"]).netloc if res["final_url"] else None,
        p_count=0,
        p_text_len=0,
        visible_text_len=0,
        markers=[],
        full_text_on_page=False,
        page_kind="not_fetched",
        text_start="",
    )
    if res["status"] == 200 and "html" in res["content_type"]:
        a = analyse_html(decode_body(res))
        out.update(
            p_count=a["p_count"],
            p_text_len=a["p_text_len"],
            visible_text_len=a["visible_text_len"],
            markers=a["markers"],
            text_start=a["text_start"],
        )
        host = (out["resolver_host"] or "").lower()
        blocked = [mk for mk in a["markers"] if mk in BLOCKING_KINDS]
        if host.endswith("news.google.com"):
            out["page_kind"] = "google_news_wrapper"
        elif "cloudflare_challenge" in blocked:
            out["page_kind"] = "challenge"
        elif "captcha" in blocked:
            out["page_kind"] = "captcha"
        elif "access_denied" in blocked:
            out["page_kind"] = "access_denied"
        elif "paywall" in blocked:
            out["page_kind"] = "paywall_or_metered"
        elif "js_required" in blocked:
            out["page_kind"] = "js_required"
        elif a["p_text_len"] >= 800:
            out["page_kind"] = "full_text"
            out["full_text_on_page"] = True
        elif a["p_text_len"] >= 200:
            out["page_kind"] = "partial_text"
        else:
            out["page_kind"] = "little_text"
    elif res["status"] == 200:
        out["page_kind"] = f"not_html:{res['content_type'] or 'unknown'}"
    elif res["status"] in (401, 402, 403, 451):
        out["page_kind"] = "access_denied"
    elif res["status"] == 429:
        out["page_kind"] = "rate_limited"
    elif res["status"] in (404, 410):
        out["page_kind"] = "not_found"
    elif res["status"] is None:
        out["page_kind"] = "connection_error"
    else:
        out["page_kind"] = f"http_{res['status']}"
    return out


# --------------------------------------------------------------------------- robots


def parse_robots(text: str) -> list[dict]:
    groups: list[dict] = []
    cur: dict | None = None
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip().lower()
        val = val.strip()
        if key == "user-agent":
            if cur is None or in_rules:
                cur = {"agents": [], "rules": [], "crawl_delay": None}
                groups.append(cur)
                in_rules = False
            cur["agents"].append(val.lower())
        elif key in ("allow", "disallow"):
            if cur is not None:
                in_rules = True
                cur["rules"].append((key == "allow", val))
        elif key == "crawl-delay" and cur is not None:
            in_rules = True
            cur["crawl_delay"] = val
    return groups


def _robots_rule_matches(pattern: str, path: str) -> bool:
    if pattern == "":
        return False
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    regex = "^" + re.escape(pattern).replace(r"\*", ".*") + ("$" if anchored else "")
    return re.match(regex, path) is not None


def robots_allows(rules: list[tuple[bool, str]], path: str) -> bool:
    """Longest-match evaluation (allow wins ties, per RFC 9309)."""
    best: tuple[int, bool] | None = None
    for allow, pattern in rules:
        if _robots_rule_matches(pattern, path):
            cand = (len(pattern), allow)
            if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                best = cand
    return True if best is None else best[1]


def check_robots(url: str, paths: list[str]) -> dict:
    res = http_get(url, "text/plain, */*;q=0.8")
    out = {
        "url": url,
        "status": res["status"],
        "error": res["error"],
        "exists": False,
        "star_rules": 0,
        "star_disallow_all": False,
        "crawl_delay": None,
        "paths_allowed": {},
    }
    if res["status"] != 200:
        return out
    text = decode_body(res)
    groups = parse_robots(text)
    star = [g for g in groups if "*" in g["agents"]]
    rules = [r for g in star for r in g["rules"]]
    delays = [g["crawl_delay"] for g in star if g["crawl_delay"]]
    out.update(
        exists=True,
        star_rules=len(rules),
        star_disallow_all=any(p == "/" and not a for a, p in rules)
        and not robots_allows(rules, "/"),
        crawl_delay=delays[0] if delays else None,
        paths_allowed={p: robots_allows(rules, p) for p in paths if p},
    )
    return out


# --------------------------------------------------------------------------- terms


def check_terms(label: str, url: str) -> dict:
    res = http_get(url, ACCEPT_HTML)
    out = {
        "label": label,
        "url": url,
        **public(res),
        "text_len": 0,
        "keyword_hits": {},
        "snippet": "",
    }
    if res["status"] == 200 and "html" in res["content_type"]:
        text = html_to_text(SCRIPT_STYLE_RE.sub(" ", decode_body(res)))
        low = text.lower()
        out["text_len"] = len(text)
        out["keyword_hits"] = {kw: low.count(kw) for kw in TERMS_KEYWORDS if kw in low}
        out["snippet"] = text[:300]
    elif res["status"] == 200:
        out["text_len"] = res["bytes"]
    return out


# --------------------------------------------------------------------------- run


def run(samples: int = 2, only: set[str] | None = None) -> dict:
    report = {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tester": {"python": sys.version.split()[0], "user_agent": UA},
        "sources": [],
    }
    for src in SOURCES:
        if only and src["id"] not in only:
            continue
        print(f"== {src['id']} ({src['language']})", file=sys.stderr)
        paths: list[str] = []
        feed_rows = []
        for feed in src["feeds"]:
            paths.append(urlsplit(feed["url"]).path or "/")
            res = http_get(feed["url"], ACCEPT_FEED)
            row = {
                "label": feed["label"],
                "url": feed["url"],
                "fetch": public(res),
                "ok": False,
                "error": None,
                "articles": [],
            }
            if res["status"] == 200:
                try:
                    entries = parse_feed(decode_body(res))
                    row.update(feed_stats(entries))
                    row["ok"] = len(entries) > 0
                    if not row["ok"]:
                        row["error"] = "feed parsed but has zero items"
                    n = min(feed.get("probe_articles", 0), samples * 3, len(entries))
                    if n and row["ok"]:
                        candidates = [e for e in entries if e["link"]]
                        # Video pages rarely carry an article body; prefer text items.
                        preferred = [e for e in candidates if "/video/" not in e["link"]]
                        if len(preferred) >= n:
                            candidates = preferred
                        for e in candidates[:n]:
                            art = probe_article(e["link"])
                            art["feed_item_title"] = e["title_text"][:100]
                            row["articles"].append(art)
                            if art.get("resolver_host"):
                                paths.append(urlsplit(art["final_url"]).path or "/")
                            time.sleep(POLITE_DELAY_S)
                except Exception as exc:  # noqa: BLE001
                    row["error"] = f"feed parse failed: {type(exc).__name__}: {exc}"
            elif res["status"] == 200:
                row["error"] = "not a feed"
            else:
                row["error"] = res["error"] or f"HTTP {res['status']}"
            feed_rows.append(row)

        robots = check_robots(src["robots_url"], paths) if src.get("robots_url") else None
        terms = [check_terms(label, url) for label, url in src.get("terms", [])]
        report["sources"].append(
            {
                "id": src["id"],
                "name": src["name"],
                "language": src["language"],
                "robots": robots,
                "terms": terms,
                "feeds": feed_rows,
            }
        )
    return report


def print_summary(report: dict) -> None:
    for src in report["sources"]:
        for f in src["feeds"]:
            if f["ok"]:
                print(
                    f"{src['id']:16s} {src['language']:2s} OK  items={f['items_count']:3d} "
                    f"text={f['feed_text_kind']:14s} median={f['median_text_len']:5d} "
                    f"latest={f['newest_published']} {f['label']}"
                )
                for a in f["articles"]:
                    print(
                        f"    article -> {a['page_kind']:20s} http={a['status']} "
                        f"p_len={a['p_text_len']:5d} markers={a['markers']} "
                        f"host={a['resolver_host']}"
                    )
            else:
                print(
                    f"{src['id']:16s} {src['language']:2s} FAIL {f['error']} "
                    f"({f['label']}: {f['url'][:70]})"
                )
        if src.get("robots"):
            r = src["robots"]
            print(
                f"    robots: status={r['status']} rules(*)={r['star_rules']} "
                f"disallow_all={r['star_disallow_all']} paths={r['paths_allowed']}"
            )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="write the full JSON report here")
    ap.add_argument("--samples", type=int, default=2, help="max article pages per feed (default 2)")
    ap.add_argument("--only", help="comma-separated source ids to check (default: all)")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    only = {s.strip() for s in args.only.split(",") if s.strip()} if args.only else None
    report = run(samples=max(1, args.samples), only=only)
    print_summary(report)
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(parent, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"\nJSON written to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
