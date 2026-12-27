# Pakistan News Agent

Collect Pakistan-related news from Iranian and international sources, remove duplicates, keep the important items, write a Persian title and short summary, get human approval in Telegram, and post to the channel.

- Full build plan: [PLAN.md](PLAN.md)
- Phase 0 report (source check, results table, proposed source list): [docs/phase-0-source-check.md](docs/phase-0-source-check.md)

## Status

| Phase | State |
|---|---|
| 0 — Source check | **Done and approved by the owner (2026-12-27)** |
| 1 — Foundation | **Done** (awaiting owner approval before Phase 2) |
| 2–7 | Planned in [PLAN.md](PLAN.md); each starts only after owner approval of the previous phase |

## Owner decisions

| Question | Answer |
|---|---|
| AI provider | NVIDIA API (owner's key; OpenAI-compatible hosted endpoints); provider kept swappable |
| Who approves posts | Owner only — Telegram `@waitforme313` (numeric user ID to be confirmed before Phase 6) |
| Categories | Politics/diplomacy, security, economy, foreign relations |
| Importance threshold | 3/5 or higher |
| Target server | Owner's PC for now; VPS in Phase 7 |
| MVP source list (final, 2026-12-27) | **Full:** Mehr (fa), Tasnim (fa), IRIB News (fa), Khabar Online (fa), Dawn (en, feed text only). **Feed-only:** IRNA, ISNA (no page scraping; never invent missing text). **Excluded for now:** BBC, Al Jazeera, Google News, Khabarfarsi, Fars. No paid news APIs or workarounds. |
| MVP publishing | Private test channel only; approval mode on |
| Candidate sources tested | Khabarfarsi, Google News, Dawn, BBC, Al Jazeera, Iranian agencies (results in the Phase 0 report) |

## Phase 1 — foundation

What exists now (all fakes; no network calls yet):

- **Settings** from `.env` / environment (`DATABASE_URL`, `LOG_LEVEL`, `SOURCES_CONFIG_PATH`); copy `.env.example` to `.env` for local use. No secrets are committed.
- **UTC JSON-friendly logging** (`app/core/logging.py`, ISO timestamps ending in `Z`).
- **Statuses** (`app/core/statuses.py`): the nine main-flow statuses `new → extracted → deduped → selected → ready → pending_approval → approved → sending → published`, side states `duplicate`, `irrelevant`, `rejected`, `failed`, and retry rules (3 attempts, 30s/60s/120s backoff).
- **Database** (`app/db/`): SQLAlchemy models for `sources`, `items`, `outputs`, `publications`, repositories as the only DB access, and Alembic migration `0001_initial` (creates the `vector` extension).
- **Interfaces + fakes**: `SourceAdapter`/`FakeSource`, `AIProvider`/`FakeAIProvider`, `Publisher`/`FakePublisher`.
- **Pipeline** (`app/pipeline/`): placeholder stages for every automatic transition, retry-aware runner with `FOR UPDATE SKIP LOCKED`, approval/rejection, and two-phase sending that persists `sending` before calling the publisher. Items left in `sending` after a crash or publish error are reported for human review and never auto-resent.
- **Entrypoints** (`app/entrypoints/`): `fetcher`, `processor`, `bot` skeletons that wait for PostgreSQL on startup and log a heartbeat.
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

# start a skeleton process (needs a reachable database)
$env:DATABASE_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"
.\.venv\Scripts\python.exe -m app.entrypoints.fetcher
```

With Docker running, `docker compose up --build` starts the database, runs migrations and launches the three processes (not verified locally in Phase 1).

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
README.md                        this file
pyproject.toml                   package metadata, pinned runtime/dev dependencies, ruff + pytest config
.env.example                     local environment template (copy to .env; no secrets)
Dockerfile, .dockerignore        app image (python:3.13-slim, non-root user)
compose.yaml                     db (pgvector/pgvector:1.0.0-pg18), migrate, fetcher, processor, bot
alembic.ini                      Alembic config (URL comes from DATABASE_URL)
config/sources.yaml              approved MVP sources with enabled/fetch_pages flags and exclusion notes
.github/workflows/ci.yml         lint + format check + migrate + tests with a pgvector service
app/core/                        statuses, settings, UTC logging
app/db/                          SQLAlchemy models, session helpers, repositories, Alembic migrations (0001_initial)
app/sources/                     source config loader, SourceAdapter interface, FakeSource
app/ai/                          AIProvider interface, FakeAIProvider
app/publishing/                  Publisher interface, FakePublisher
app/pipeline/                    stages, runner, approve/reject, two-phase send
app/entrypoints/                 fetcher, processor, bot skeletons
tests/unit/                      status, settings, sources config, fakes, logging tests
tests/integration/               real PostgreSQL tests (journey, retries, approval, send, repositories, migrations)
tests/test_phase0_source_check.py unit tests for the Phase 0 probe's parsing/robots/marker logic
docs/phase-0-source-check.md     report: table, rules/terms, approved source list, MVP settings
docs/phase-0-source-check.json   raw probe output (checked_at 2026-12-26T17:46:57Z)
scripts/phase0_source_check.py   stdlib-only probe (feeds, sample article pages, robots.txt, terms pages)
```
