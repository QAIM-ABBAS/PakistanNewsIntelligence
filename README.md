# Pakistan News Agent

Collect Pakistan-related news from Iranian and international sources, remove duplicates, keep the important items, write a Persian title and short summary, get human approval in Telegram, and post to the channel.

- Full build plan: [PLAN.md](PLAN.md)
- Phase 0 report (source check, results table, proposed source list): [docs/phase-0-source-check.md](docs/phase-0-source-check.md)

## Status

| Phase | State |
|---|---|
| 0 — Source check | **Done and approved by the owner (2026-12-27)** |
| 1 — Foundation | **Done and approved by the owner (2026-12-27)** |
| 2 — Collection | **Done** (includes opt-in, disabled Google News adapter added 2026-12-27) |
| 3 — Text extraction | **Done** (awaiting owner approval before Phase 4) |
| 4–7 | Planned in [PLAN.md](PLAN.md); each starts only after owner approval of the previous phase |

## Owner decisions

| Question | Answer |
|---|---|
| AI provider | NVIDIA API (owner's key; OpenAI-compatible hosted endpoints); provider kept swappable |
| Who approves posts | Owner only — Telegram `@waitforme313` (numeric user ID to be confirmed before Phase 6) |
| Categories | Politics/diplomacy, security, economy, foreign relations |
| Importance threshold | 3/5 or higher |
| Target server | Owner's PC for now; VPS in Phase 7 |
| MVP source list (final, 2026-12-27) | **Full:** Mehr (fa), Tasnim (fa), IRIB News (fa), Khabar Online (fa), Dawn (en, feed text only). **Feed-only:** IRNA, ISNA (no page scraping; never invent missing text). **Excluded for now:** BBC, Al Jazeera, Google News, Khabarfarsi, Fars. No paid news APIs or workarounds. |
| Google News follow-up (2026-12-27) | Prototypes reviewed; one opt-in adapter added as `google-news-en` with `enabled: false`. Disabled unless the owner enables it; decode results (including failures) are cached permanently. |
| MVP publishing | Private test channel only; approval mode on |
| Candidate sources tested | Khabarfarsi, Google News, Dawn, BBC, Al Jazeera, Iranian agencies (results in the Phase 0 report) |

## Phase 1 — foundation

What Phase 1 added (the AI provider and publisher are still fakes; collection became real in Phase 2):

- **Settings** from `.env` / environment (`DATABASE_URL`, `LOG_LEVEL`, `SOURCES_CONFIG_PATH`); copy `.env.example` to `.env` for local use. No secrets are committed.
- **UTC JSON-friendly logging** (`app/core/logging.py`, ISO timestamps ending in `Z`).
- **Statuses** (`app/core/statuses.py`): the nine main-flow statuses `new → extracted → deduped → selected → ready → pending_approval → approved → sending → published`, side states `duplicate`, `irrelevant`, `rejected`, `failed`, and retry rules (3 attempts, 30s/60s/120s backoff).
- **Database** (`app/db/`): SQLAlchemy models for `sources`, `items`, `outputs`, `publications`, repositories as the only DB access, and Alembic migration `0001_initial` (creates the `vector` extension).
- **Interfaces + fakes**: `SourceAdapter`/`FakeSource`, `AIProvider`/`FakeAIProvider`, `Publisher`/`FakePublisher`.
- **Pipeline** (`app/pipeline/`): placeholder stages for every automatic transition, retry-aware runner with `FOR UPDATE SKIP LOCKED`, approval/rejection, and two-phase sending that persists `sending` before calling the publisher. Items left in `sending` after a crash or publish error are reported for human review and never auto-resent.
- **Entrypoints** (`app/entrypoints/`): `fetcher`, `processor`, `bot` process entrypoints that wait for PostgreSQL on startup; `fetcher` collects feeds (Phases 2–3), `processor` now runs the extraction loop (Phase 3), and `bot` is still a skeleton.
- **`config/sources.yaml`**: the owner-approved MVP source list (all enabled) plus exclusion notes.
- **Docker Compose** (`compose.yaml`: `db`, one-shot `migrate`, `fetcher`, `processor`, `bot`) and **GitHub Actions CI** (`.github/workflows/ci.yml`). Compose/CI images were not runtime-tested locally because Docker was intentionally not started.

Run locally (Windows PowerShell, from the repo root):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# lint and format check
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .

# all tests: unit + integration; integration uses TEST_DATABASE_URL if set,
# otherwise it starts a temporary PostgreSQL 18 + pgvector via embedded-postgres
.\.venv\Scripts\python.exe -m pytest

# migrations against your configured DATABASE_URL (or set TEST_DATABASE_URL to use a container)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head

# start the fetcher: syncs disabled/enabled sources, then polls enabled feeds
# on their fetch_interval_seconds (needs a reachable database)
$env:DATABASE_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"
.\.venv\Scripts\python.exe -m app.entrypoints.fetcher

# start the processor: extracts article text for `new` items (Phase 3)
.\.venv\Scripts\python.exe -m app.entrypoints.processor
```

With Docker running, `docker compose up --build` starts the database, runs migrations and launches the three processes (not verified locally because Docker was not started).

## Phase 2 — collection

What Phase 2 adds:

- **RSS/Atom adapter** (`app/sources/rss.py`) using pinned `httpx==0.29.0` and `feedparser==6.0.14`: 25 s timeout, redirects, honest `PakistanNewsAgent/0.1` User-Agent; strips HTML from titles/summaries, keeps the longer of `<description>` and `<content:encoded>`, parses dates to UTC. Feed/page errors become `FeedError`.
- **URL normalization** (`app/sources/urls.py`): deterministic, idempotent canonical URLs — lowercase scheme/host, drop default ports/credentials/fragments/trailing slash/tracking query parameters (`utm_*`, `fbclid`, `gclid`, `oc`, `ref`, …), sort query parameters, percent-encode non-ASCII paths (IRIB News) with uppercase hex. Invalid URLs are skipped.
- **Khabar Online** uses `url_from: guid` in `config/sources.yaml` so item URLs come from `<guid>`, not the unreliable `/tiny/` `<link>` redirector.
- **Google News (opt-in, disabled by default)** (`app/sources/google_news.py`): `config/sources.yaml` has `google-news-en` with `type: google_news` and `enabled: false`. It fetches the Google News RSS feed with the existing `feedparser` stack, resolves opaque `/rss/articles/...` wrappers through the wrapper page plus the undocumented batchexecute RPC (rewritten from the prototype, not copied), and spaces every decode request by 2 seconds. Every attempt (success **or** failure) is cached permanently in the `google_news_links` table (Alembic `0002_google_news_links`) keyed by the normalized wrapper URL, so the same link is never decoded twice; failed decodes keep the wrapper URL and headline-only (`body_origin=none`) without stopping the rest of the feed or other sources. Google News RSS text is ignored as article body because it is only linked headline/source markup. Legacy `news.google.com/url?q=` / `?url=` redirect links are still safely unwrapped by URL normalization.
- **Saving new items** (`app/pipeline/collection.py`, `app/db/repositories.py`): `INSERT ... ON CONFLICT (canonical_url) DO NOTHING` makes reruns idempotent and race-safe; new items start as `new` with `body_origin=feed` when feed text exists or `none` otherwise, language from config, `fetched_at`/`published_at` in UTC. Re-running a feed inserts no duplicates.
- **Per-source error isolation**: each source is collected in its own try/except; failures update `sources.last_error` and success sets `sources.last_success_at` and clears the error. One broken source never stops the others.
- **Fetcher process** (`app/entrypoints/fetcher.py`) now runs collection rounds, polling every 5 s and collecting each source when its own `fetch_interval_seconds` is due. Live check on 2026-12-26/27: all 7 enabled feeds parsed successfully with this adapter.
- **Tests**: 73 unit + 44 integration = 117 passing (URL normalizer, RSS/Atom adapter with `httpx.MockTransport`, Google News adapter with saved fixtures, fetcher scheduling, collection idempotency, per-source isolation, Khabar `<guid>`, skip/duplicate counts).

Run collection locally (needs PostgreSQL with migrations applied):

```powershell
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
.\.venv\Scripts\python.exe -m app.entrypoints.fetcher
```

## Phase 3 — text extraction

What Phase 3 adds:

- **Extraction stage** (`app/pipeline/extract.py`): `new → extracted`. Feed text at least `EXTRACT_MIN_CHARS` (default 500) is kept untouched. Shorter feed text triggers a page fetch only when the source has `fetch_pages: true`; a page is never fetched for feed-only sources (Dawn, IRNA, ISNA) or for undecoded Google News wrapper URLs. Page text replaces the feed text only when it is longer; `body_origin=page` in that case. If the page is unavailable, disallowed, or yields no text, any existing short feed text is kept (`body_origin=feed`), and an item with no text becomes `body_origin=none` with a `null` body and continues headline-only. Extraction failures never fail the item; it still advances to `extracted`.
- **Page fetcher** (`app/extraction.py`): `WebPageExtractor` checks `robots.txt` first (cached per origin; 4xx means allow, 429/5xx/network errors mean skip conservatively), enforces a timeout (`EXTRACT_TIMEOUT_SECONDS`, default 20), a per-site delay between HTTP requests (`EXTRACT_SITE_DELAY_SECONDS`, default 2 s), an HTML content-type check, a 2 MB response-size limit (larger responses are skipped), and extracts the main article text with pinned `trafilatura==2.4.0` (`favor_recall=True`, no comments/tables). It never attempts to bypass paywalls or bot blocks; 401/402/403/404/429/5xx pages are skipped.
- **Settings** (`app/core/settings.py`, `.env.example`): `EXTRACT_MIN_CHARS` (default 500), `EXTRACT_TIMEOUT_SECONDS` (default 20), `EXTRACT_SITE_DELAY_SECONDS` (default 2). `SOURCES_CONFIG_PATH` is now documented in `.env.example` too.
- **Processor process** (`app/entrypoints/processor.py`): starts a real extraction loop using a persistent HTTP client, claims due `new` items with the existing `FOR UPDATE SKIP LOCKED` runner, logs transitions, reports items stuck in `sending` for human review, and backs off via the existing retry rules only for unexpected errors. `run_processor_loop(..., max_cycles=...)` is testable without sleeping forever.
- **Tests**: 88 unit + 36 integration + 15 Phase 0 probe tests = 139 passing, covering saved HTML fixture extraction with real trafilatura, robots allow/disallow/unreachable rules, timeout/HTTP/content-type skips, per-host rate limiting, configurable threshold, page vs feed text precedence, feed-only sources never fetching pages, headline-only fallback (`body_origin=none`), Google News wrapper skipping, and the processor loop. `ruff check .` and `ruff format --check .` pass.

Run extraction locally (needs PostgreSQL with migrations applied; fetcher collects items first if needed):

```powershell
.\.venv\Scripts\python.exe -m app.entrypoints.processor
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Against a migrated local database, run the fetcher, then the processor; `items` should move `new → extracted` and short/blocked pages should keep feed text or end with `body_origin = none`.

## Phase 0 — source check

The probe and its unit tests need only Python 3.13's standard library (no venv or pip installs needed for that script).

```powershell
# probe all candidate sources (~3 minutes; writes the raw JSON and prints a summary)
python scripts/phase0_source_check.py --out docs/phase-0-source-check.json

# probe only some sources
python scripts/phase0_source_check.py --only dawn,mehr-fa --out docs/phase-0-source-check.json

# unit tests (no network)
python -m unittest discover -s tests -p "test_*.py"
```

Files so far:

```
PLAN.md                          build plan (owner-owned; do not edit)
prototypes/                      owner-provided prototypes (chat.py, chatt.py; excluded from lint, not used by app code)
README.md                        this file
pyproject.toml                   package metadata, pinned runtime/dev dependencies, ruff + pytest config
.env.example                     local environment template (copy to .env; no secrets)
Dockerfile, .dockerignore        app image (python:3.13-slim, non-root user)
compose.yaml                     db (pgvector/pgvector:1.0.0-pg18), migrate, fetcher, processor, bot
alembic.ini                      Alembic config (URL comes from DATABASE_URL)
config/sources.yaml              approved MVP sources (all enabled) plus opt-in disabled google-news-en
.github/workflows/ci.yml         lint + format check + migrate + tests with a pgvector service
app/core/                        statuses, settings, UTC logging
app/db/                          SQLAlchemy models, session helpers, repositories, decode cache, Alembic migrations (0001_initial, 0002_google_news_links)
app/sources/                     source config loader, SourceAdapter, FakeSource, RSS adapter, Google News adapter, URL normalizer
app/extraction.py                robots-aware page fetcher, per-site delay, trafilatura text extraction
app/ai/                          AIProvider interface, FakeAIProvider
app/publishing/                  Publisher interface, FakePublisher
app/pipeline/                    stages (real extraction; placeholders for later phases), runner, collection, approve/reject, two-phase send
app/entrypoints/                 fetcher (collection loop), processor (extraction loop), bot skeleton
tests/unit/                      status, settings, sources config, URLs, RSS/Google News adapters, extraction/robots, processor/fetcher loops, fakes, logging tests
tests/integration/               real PostgreSQL tests (journey, retries, approval, send, repositories, collection, Google News cache, extraction, migrations)
tests/fixtures/google_news/      saved Google News RSS, wrapper page and batchexecute fixtures (no live network in tests)
tests/fixtures/extraction/       saved article HTML fixture for trafilatura extraction tests
tests/test_phase0_source_check.py unit tests for the Phase 0 probe's parsing/robots/marker logic
docs/phase-0-source-check.md     report: table, rules/terms, approved source list, MVP settings
docs/phase-0-source-check.json   raw probe output (checked_at 2026-12-26T17:46:57Z)
scripts/phase0_source_check.py   stdlib-only probe (feeds, sample article pages, robots.txt, terms pages)
```
