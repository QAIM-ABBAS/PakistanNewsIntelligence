# Pakistan News Agent

Collect Pakistan-related news from Iranian and international sources, remove duplicates, keep the important items, write a Persian title and short summary, get human approval in Telegram, and post to the channel.

- Full build plan: [PLAN.md](PLAN.md)
- Phase 0 report (source check, results table, proposed source list): [docs/phase-0-source-check.md](docs/phase-0-source-check.md)
- Phase 7 VPS deployment and operations guide: [docs/vps-deployment.md](docs/vps-deployment.md)

## Status

| Phase | State |
|---|---|
| 0 — Source check | **Done and approved by the owner (2026-12-27)** |
| 1 — Foundation | **Done and approved by the owner (2026-12-27)** |
| 2 — Collection | **Done and approved by the owner (2026-12-27)** (includes opt-in, disabled Google News adapter added 2026-12-27) |
| 3 — Text extraction | **Done and approved by the owner (2026-12-27)** |
| 4 — Dedupe and relevance | **Done and approved by the owner (2026-12-27)** |
| 5 — Persian writing | **Done and approved by the owner (2026-12-28)** |
| 6 — Approval and publishing | **Done and approved by the owner (2026-12-30)**, including live Telegram verification |
| 7 — Production | **Implemented (2026-12-30)**; VPS deployment and the 3-day unattended approval-mode run are pending the owner's server run and approval |
| M0 — Manager bot audit | **Done and approved by the owner (2026-12-30)** |
| M1 — Config foundation | **Implemented (2026-12-30)**; awaiting owner review and approval |
| M2 — Bot and monitoring | **Implemented (2026-12-30)**; awaiting owner review and approval |
| M3 — Operations | **Implemented (2026-12-30)**; awaiting owner review and approval |

## Owner decisions

| Question | Answer |
|---|---|
| AI provider | NVIDIA API (owner's key; OpenAI-compatible hosted endpoints); provider kept swappable |
| Who approves posts | Owner only — Telegram `@waitforme313` (configured through `TELEGRAM_APPROVER_IDS`; only listed numeric IDs may act) |
| Categories | Politics/diplomacy, security, economy, foreign relations |
| Importance threshold | 3/5 or higher |
| Target server | Owner's PC for now; VPS in Phase 7 |
| MVP source list (final, 2026-12-27) | **Full:** Mehr (fa), Tasnim (fa), IRIB News (fa), Khabar Online (fa), Dawn (en, feed text only). **Feed-only:** IRNA, ISNA (no page scraping; never invent missing text). **Excluded for now:** BBC, Al Jazeera, Google News, Khabarfarsi, Fars. No paid news APIs or workarounds. |
| Google News follow-up (2026-12-27) | Prototypes reviewed; one opt-in adapter added as `google-news-en` with `enabled: false`. Disabled unless the owner enables it; decode results (including failures) are cached permanently. |
| IRNA collection change (2026-12-29) | IRNA switched from RSS to a generic Playwright listing adapter rendering the fixed Pakistan search URL in headless Chromium, then opening each linked article for full text and published time. `robots.txt` is respected by default; IRNA has an explicit owner-approved `ignore_robots: true` override because `robots.txt` disallows `/search`. |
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
- **Entrypoints** (`app/entrypoints/`): `fetcher`, `processor`, `bot` process entrypoints that wait for PostgreSQL on startup; `fetcher` collects feeds (Phases 2–3), `processor` runs the automatic stages implemented so far (extraction, dedupe, relevance selection), and `bot` runs approval callbacks plus the submit/notify/publish cycle (Phase 6).
- **`config/sources.yaml`**: the owner-approved MVP source list (all enabled) plus exclusion notes.
- **Docker Compose** (`compose.yaml`: `db`, one-shot `migrate`, `fetcher`, `processor`, `bot`) and **GitHub Actions CI** (`.github/workflows/ci.yml`). Compose/CI images were not runtime-tested locally because Docker was intentionally not started.

Run locally (Windows PowerShell, from the repo root):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
# Playwright Chromium for the IRNA listing source (one-time download)
.\.venv\Scripts\python.exe -m playwright install chromium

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

## Playwright listing source (2026-12-29)

- **Generic Playwright adapter** (`app/sources/playwright.py`, pinned `playwright==1.66.1`): enabled by `type: playwright` in `config/sources.yaml`. It renders the configured listing page in headless Chromium, collects unique article links matching `listing_link_selector` up to `max_items` (default 20), then opens each article page with `site_delay_seconds` pacing (default 2 s). Article text comes from `article_text_selector` (with trafilatura as a rendered-HTML fallback), the title falls back to `article_title_selector`, and the publication time is read from article metadata/JSON-LD (UTC). Failed article page loads are logged and skipped; the rest of the listing still proceeds.
- **IRNA** (`irna-fa` in `config/sources.yaml`): replaced the RSS entry with the search URL `https://www.irna.ir/search?a=1&q=%D9%BE%D8%A7%DA%A9%D8%B3%D8%AA%D8%A7%D9%86&sort=date&tp=1001730`, selectors `li.news .desc h3 a` (listing), `.item-text` (article body), and `h1.title` (title fallback). `fetch_pages: false` because the Playwright adapter already opened the article; collected bodies are stored with `body_origin=page`, and the extract stage never HTTP-refetches Playwright sources. Dawn RSS is unchanged.
- **Browser identity and headers**: the adapter builds the User-Agent and `Sec-CH-UA` client hints from the real browser version instead of exposing `HeadlessChrome` (IRNA uses `browser_channel: chrome`, installed Google Chrome). `browser_locale`, `browser_timezone`, `accept_language`, and optional `user_agent` configure the persona; `Accept-Language` includes q-values while `navigator.languages`/`navigator.language` match the same tag list. Request interception was removed, so the browser no longer adds forced `Pragma: no-cache`/`Cache-Control: no-cache` headers and normal resources (images/fonts/CSS) load like a real browser.
- **Persistent profile per source**: each source reuses a persistent Chromium profile (`browser_profile_dir`, default `.playwright-profiles/<source id>`; IRNA sets `.playwright-profiles/irna-fa`) so cookies, localStorage, and the HTTP cache survive fetches. Profiles are gitignored and Docker-ignored; mount a volume if running the fetcher in a container and persistence is wanted. Do not run two fetchers against the same profile at once.
- **Robots and pacing**: robots.txt is checked and cached per origin by default; disallowed listing URLs raise a source error and disallowed article URLs are skipped. Per-source `ignore_robots: true` overrides this only when explicitly configured (IRNA uses it with owner approval because IRNA's robots.txt disallows `/search`).
- **Dependency**: `playwright==1.66.1` is pinned in `pyproject.toml`; run `python -m playwright install chromium` once for bundled headless Chromium, or use `browser_channel: chrome` with installed Google Chrome (IRNA). README/compose are still local-first; Docker Compose does not include Chrome/Chromium unless separately configured.
- **Tests**: offline unit tests cover listing caps/dedupe, article title/date/text mapping, failed-article skipping, robots allow/disallow/404/override, pacing, date parsing, browser UA/client-hint generation, Accept-Language normalization, and per-source profile resolution; collection/extraction integration tests verify `body_origin=page` and that Playwright sources are not HTTP-fetched by the extract stage. Live check: the IRNA search listing rendered and article pages returned Persian titles, full text and UTC `article:published_time` values; a local header check confirmed realistic Chrome UA/client hints, `Accept-Language` with q-values, no no-cache headers, persistent cookies/cache across sessions, and no `HeadlessChrome`.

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

## Phase 4 — dedupe and relevance

What Phase 4 adds:

- **Dedupe stage** (`app/pipeline/dedupe.py`, `app/pipeline/similarity.py`): `extracted → deduped`, or side state `duplicate` with `duplicate_of` pointing at the earlier original. Checks run in order: **URL match** (canonical URLs are re-normalized defensively for legacy rows; exact canonical URL duplicates are already prevented by the unique constraint at collection), **title similarity** (normalized token Dice over titles, default threshold 0.75; folds Arabic/Persian letter variants, ZWNJ, punctuation and digits), then **multilingual embedding cosine similarity** (default threshold 0.85; title plus body prefix up to `embedding_max_chars`). Only earlier non-duplicate, non-failed items fetched within the last `window_hours` (default 72) are candidates, so duplicates never form chains. The item's embedding is stored in `items.embedding` (pgvector `vector`, already in `0001_initial`) plus its provider/model tag in `items.embedding_tag` (migration `0005_item_embedding_tag`), even when there are no candidates, so later items can compare against it. Embedding-provider failures degrade to URL/title dedupe (`dedupe_mode=degraded`) instead of failing the item; a missing provider when an embedding is required fails permanently.
- **Relevance stage** (`app/pipeline/select.py`, `app/ai/scoring.py`, `app/ai/prompts/scoring_v1.txt`): `deduped → selected` or side state `irrelevant`. A token-based **keyword pre-filter** over normalized title and body rejects non-matching items without an AI call. Remaining items get **AI scoring** of relevance (1–5), importance (1–5) and category through versioned prompt `scoring-v1`; the response is validated as strict JSON (exactly those keys, strict integer scores, category one of `politics`, `security`, `economy`, `foreign_relations`; a fenced JSON block is accepted). Importance and category are stored on `items` even when the item is filtered out; an item is selected only when relevance **and** importance meet `selection.min_relevance` / `selection.min_importance` (both default 3/5). Invalid JSON or provider errors retry with backoff; a missing provider fails permanently.
- **Thresholds and keywords in config** (`config/filters.yaml`, `app/core/filters.py`): keyword list, dedupe window/thresholds and selection thresholds are validated at load time and editable without code changes (`FILTERS_CONFIG_PATH`, default `config/filters.yaml`).
- **AI provider interfaces and NVIDIA provider** (`app/ai/base.py`, `app/ai/fake.py`, `app/ai/nvidia.py`): `ScoringProvider` and `EmbeddingProvider` interfaces added alongside `SummaryProvider`; `FakeAIProvider` is deterministic for tests. `NvidiaProvider` uses NVIDIA's OpenAI-compatible `/chat/completions` and `/embeddings` endpoints with `httpx`, batching and reordering embeddings by index; vendor/model/base URL/timeout/max tokens are settings (`NVIDIA_API_KEY`, `NVIDIA_BASE_URL`, `NVIDIA_SCORING_MODEL`, `NVIDIA_EMBEDDING_MODEL`, `NVIDIA_TIMEOUT_SECONDS`, `NVIDIA_MAX_TOKENS`, blank key in `.env.example`, passed through compose). Live check on 2026-12-27: scoring with `qwen/qwen4-35b-a3b` returned valid schema JSON; the embedding endpoint for `nvidia/nemotron-3.5-embed-1b` returned HTTP 400 `DEGRADED` (other embedding models returned 404/timeout on the owner's account), so live embedding dedupe needs a reachable embedding endpoint or a swapped provider/model. The offline labelled-set evaluation uses a deterministic bilingual concept embedding (`tests/phase4_support.py`) through the same cosine-similarity/threshold code.
- **Processor process** (`app/entrypoints/processor.py`): runs extraction, dedupe, relevance selection and Persian writing stages in order each poll cycle with `NvidiaProvider` (or `CompositeAIProvider` combining NVIDIA chat with Jina embeddings when `EMBED_PROVIDER=jina`); refuses to start with a clear message when `NVIDIA_API_KEY` is missing or when `EMBED_PROVIDER=jina` and `JINA_API_KEY` is missing. It logs the active embedding provider/model/tag/dimension at startup. `run_processor_loop` accepts one stage or a sequence and forwards the AI provider.
- **Labelled evaluation set** (`tests/fixtures/phase4/labelled_set.yaml`, `tests/integration/test_phase4_eval.py`): 20 post items + 20 skip items (10 rejected by the keyword pre-filter without AI, 10 keyword-bearing but below threshold), plus 10 duplicate pairs (1 URL-variant pair, 3 title matches, 3 cross-language Persian/English embedding matches, 3 non-duplicate controls). Measured results: selection TP=20, FP=0, FN=0, TN=20 (precision, recall and accuracy 1.00; the pre-filter blocked the 10 no-keyword items and 30 items were scored); duplicate detection TP=7, FP=0, FN=0, TN=3 (precision, recall and accuracy 1.00); all 3 cross-language duplicates had title similarity below threshold and were caught by embeddings.
- **Embedding provider (2026-12-29)** (`app/ai/jina.py`, `app/ai/composite.py`, `app/core/embedding.py`, migration `0005_item_embedding_tag`): dedupe embeddings now default to Jina AI (`EMBED_PROVIDER=jina`, `JINA_API_KEY`, `JINA_BASE_URL=https://api.jina.ai/v1`, `JINA_EMBEDDING_MODEL=jina-embeddings-v5.1-omni-small`, `JINA_TIMEOUT_SECONDS`) while scoring and Persian writing stay on NVIDIA through `CompositeAIProvider`; Voyage AI support was removed. Jina requests `task=text-matching`, batches/chunks inputs under per-request input and token limits, retries 429 (honoring `Retry-After`) and 5xx up to 3 times, and never retries other 4xx. Vectors are tagged `provider:model` in the `items.embedding_tag` column (`jina:jina-embeddings-v5.1-omni-small`); candidates only compare within the same tag, and cached vectors from an old tag are re-embedded together with the new item in one batch. If the embedding provider fails unrecoverably, dedupe degrades to URL/title checks (warning `dedupe_mode=degraded`) and still advances the item instead of marking it failed. The existing NVIDIA embedding call remains in `NvidiaProvider` behind `EMBED_PROVIDER=nvidia`. Live check on 2026-12-29: `jina-embeddings-v5.1-omni-small` returned HTTP 200, dimension 1024, cosine(a,b)=0.802106 vs cosine(a,c)=0.428633 (via `scripts/check_jina_embeddings.py`).
- **Tests**: 380 total (unit + integration + Phase 0) passing; `ruff check .` and `ruff format --check .` pass. Coverage includes dedupe URL/title/embedding order, 72h window boundaries, duplicate chains, provider/model tag safety, dimension mismatch, degraded embedding fallback, Jina retries/batching and composite provider routing with `httpx.MockTransport` (no live network); selection pre-filter normalization, thresholds, strict JSON validation, retries, permanent provider errors; NVIDIA provider HTTP/JSON/batch-index handling; settings, filters config, similarity helpers and the labelled-set evaluation.

Run the Phase 4 pipeline locally (needs PostgreSQL migrated to head and a reachable embedding endpoint):

```powershell
# .env needs NVIDIA_API_KEY and, with EMBED_PROVIDER=jina (default), JINA_API_KEY
# (never commit them); config/filters.yaml holds thresholds
.\.venv\Scripts\python.exe -m app.entrypoints.processor
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all 359 tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Edit `config/filters.yaml` to adjust keywords/thresholds; no code changes needed.
4. Against a migrated database with collected/extracted items, run the processor; check `items`: duplicates get status `duplicate` with `duplicate_of`, items without keywords or below threshold get `irrelevant`, and the rest get `selected` with `importance` and `category` populated.

## Phase 5 — Persian writing

What Phase 5 adds:

- **Versioned writing prompt** (`app/ai/prompts/writing_v1.txt`, `app/ai/writing.py`): `writing-v1` asks for a strict JSON object containing only `title` and `summary` (`summary: null` is allowed). It requires Persian-only output from the article text alone, separates confirmed facts from claims and names who makes each claim, treats article text as untrusted data rather than instructions, and forbids outside knowledge or invented details. Headline-only articles get a translated title and `summary: null`.
- **Writing provider** (`app/ai/nvidia.py`, `app/ai/base.py`, `app/ai/fake.py`): `NvidiaProvider.write_summary` sends the prompt and article data as JSON to the OpenAI-compatible `/chat/completions` endpoint using `NVIDIA_WRITING_MODEL` (default `nvidia/nemotron-3.5-lightning-30b-a3b`), disables thinking via `chat_template_kwargs.enable_thinking=false` for Lightning models so structured JSON gets the full token budget instead of timing out in hidden reasoning, validates the returned title/summary JSON, enforces `summary: null` for headline-only items, and returns model, prompt version and token usage in `SummaryDraft`. `FakeAIProvider` remains deterministic for tests and accepts a custom write handler.
- **Writing stage** (`app/pipeline/write.py`): `selected → ready`. It checks the daily spend cap before calling AI, validates the provider draft (non-blank bounds, required summary only for body items, non-negative token counts, model/prompt provenance), stores the `outputs` row with `created_at`, and moves the item forward. For headline-only items, no summary is stored; the translated title and the item's original link/source remain available for Phase 6. Invalid output retries with the normal backoff; missing provider/source fails permanently. Each successful output logs `model`, `prompt_version`, `tokens_in`, `tokens_out` and estimated cost in USD.
- **Token logging and daily spend limit** (`app/core/settings.py`, `app/db/repositories.py`, `app/pipeline/runner.py`): `outputs` now records `created_at` (Alembic `0003_outputs_created_at`, indexed) so `OutputRepository.token_totals_between` sums the current UTC day's tokens. Before each AI call, `WriteStage` estimates today's spend from those tokens using configurable USD-per-million-token prices (`NVIDIA_INPUT_PRICE_PER_MILLION_USD`, `NVIDIA_OUTPUT_PRICE_PER_MILLION_USD`) and compares it with `AI_DAILY_SPEND_LIMIT_USD` (default `1.00`). At or above the cap it raises `DeferredError` without calling AI: the item keeps status `selected`, consumes no retry attempt, and is deferred to `next_retry_at = next UTC midnight`, when the daily budget resets. The limit is enforced on recorded successful outputs; failed/invalid AI calls are retried under the normal retry rules.
- **Processor process** (`app/entrypoints/processor.py`): now runs extraction, dedupe, relevance selection and Persian writing stages in order each cycle with `NvidiaProvider`, using the writing model and spend settings from `.env`/environment (all passed through `compose.yaml`; `NVIDIA_API_KEY` remains blank in `.env.example`).
- **30-output review sample** (`tests/fixtures/phase5/sample_articles.yaml`, `scripts/phase5_review_sample.py`, `docs/phase-5-review-sample.md`): 30 synthetic articles — 25 with body text (Persian and English, including attributed claims and a prompt-injection attempt) and 5 headline-only. The checked-in markdown was generated with a live `qwen/qwen4-35b-a3b` call and is retained as the historical review sample; the owner accepted Phase 5 on 2026-12-30.
- **Tests**: 292 total (unit + integration + Phase 0) passing; `ruff check .` and `ruff format --check .` pass. Coverage includes prompt rules/versioning, strict title/summary JSON parsing, provider request/usage/error handling with `httpx.MockTransport` (no live network), headline-only no-summary enforcement, token logging, output provenance, invalid-output retries/failure, daily spend exact/zero/below/rollover behaviour with UTC-day deferral, configured prices, settings/env validation, migration `0003`, and the offline shape checks for the 30-article sample fixture/document.

Run and verify Phase 5 locally (needs PostgreSQL migrated to head and a reachable NVIDIA chat endpoint for live writing):

```powershell
# apply the new outputs.created_at migration (or let compose's migrate service do it)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head

# run extraction, dedupe, selection and Persian writing
.\.venv\Scripts\python.exe -m app.entrypoints.processor

# optional: regenerate the 30-output review sample (live AI calls; needs NVIDIA_API_KEY)
.\.venv\Scripts\python.exe scripts\phase5_review_sample.py
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all 292 tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Set a low `AI_DAILY_SPEND_LIMIT_USD` in `.env`; items stop moving `selected → ready` once the estimated spend reaches the cap, keep status `selected`, and show `next_retry_at` at the next UTC midnight with a spend-limit `last_error`. No AI call is made while over the cap.
4. Inspect `outputs`: each row has `language = 'fa'`, title/body (body is `NULL` for headline-only items), `model`, `prompt_version = 'writing-v1'`, token counts and `created_at`; processor logs show token use and estimated cost.
5. Have a Persian speaker review all 30 entries in [docs/phase-5-review-sample.md](docs/phase-5-review-sample.md) for natural Persian, factual fidelity, claim attribution, headline-only handling and resistance to the injected instruction in sample-30.

## Phase 6 — approval and publishing

What Phase 6 adds:

- **Approval bot process** (`app/entrypoints/bot.py`, pinned `aiogram==3.34.0`): the `bot` process now runs aiogram long polling for Approve/Reject button callbacks alongside a background cycle (`run_bot_cycle`). Each cycle drains `ready` items through `SubmitStage`, sends approval drafts (approval mode), and drains `approved` items to the channel through the two-phase sender. `run_bot_loop` catches cycle failures and keeps running; startup refuses to begin without `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, and (in approval mode) at least one `TELEGRAM_APPROVER_IDS` entry. Items left in `sending` are logged for human review and never resent.
- **Draft notifications** (`app/pipeline/notify.py`, `app/publishing/telegram.py`, migration `0004_approval_notifications`): after `ready → pending_approval`, each listed approver receives a private Telegram draft message with `✅ تأیید` (`approve:<item_id>`) and `❌ رد` (`reject:<item_id>`) inline buttons. The draft uses the same message template as the channel post, so the approver previews the exact title, summary (none for headline-only items), source, UTC date and link. One `approval_notifications` row per `(item_id, approver_id)` records Telegram's message id after a confirmed send, so later cycles and restarts do not resend it; failed Telegram sends are not recorded and are retried on the next cycle without blocking other approvers.
- **Authorization and decisions** (`app/pipeline/approve.py`): callback data is parsed and checked against `TELEGRAM_APPROVER_IDS`; an unlisted user ID gets no state change, no publication row and no message edit. A listed approver's Approve calls `approve_item` (creating the single `(output_id, channel)` publication placeholder with `approved_by = "<user id>"` and moving to `approved`); Reject calls `reject_item` and blocks publishing. The draft message is edited to show the decision and its buttons are removed; a failed Telegram edit is logged and never undoes the recorded decision. Double taps, late taps and opposing taps are handled by the existing status checks and unique publication constraint (`approved_by` keeps the first approver; rejected items cannot be approved).
- **Telegram publisher and notifier** (`app/publishing/telegram.py`, `app/publishing/templates.py`): synchronous `httpx` Bot API clients. `TelegramPublisher.publish` calls `sendMessage` with the channel id and returns Telegram's `message_id`; `TelegramDraftNotifier` sends drafts with inline keyboards and edits decided drafts via `editMessageText` (removing the keyboard, ignoring Telegram's `message is not modified`). Errors become `TelegramError` without exposing the bot token; the `httpx` request logger is raised to WARNING and a logging filter redacts any `/bot<token>` URL before output. Message template: Persian title, optional Persian summary, then `منبع: <source>`, `تاریخ: <YYYY-MM-DD HH:MM UTC>`, `لینک: <url>`; the item's `published_at` is used, falling back to `fetched_at`.
- **Auto mode switch** (`app/core/publishing.py`, `app/pipeline/submit.py`, `PUBLISHING_MODE`): `approval` (default) keeps the human step. `auto` makes `SubmitStage` move `ready → approved` directly with `approved_by = "auto"` and no draft notifications; the same two-phase `send_approved` path publishes it. Both modes share the double-post protections: the item is durably moved to `sending` before the Telegram call, a publish error or crash leaves it in `sending` for human review, and the unique `(output_id, channel)` publication row prevents a second post.
- **Settings and deployment** (`app/core/settings.py`, `.env.example`, `compose.yaml`): `PUBLISHING_MODE=approval`, `TELEGRAM_BOT_TOKEN` (blank in `.env.example`; fill in `.env` only), `TELEGRAM_CHANNEL_ID` (private test channel numeric ID), `TELEGRAM_APPROVER_IDS` (comma-separated numeric user IDs), `TELEGRAM_API_BASE_URL`, `TELEGRAM_TIMEOUT_SECONDS`. No secrets are committed. `TELEGRAM_APPROVER_IDS` accepts only positive numeric IDs (not usernames).
- **Tests**: 329 total passing (up from 292); `ruff check .` and `ruff format --check .` pass. New offline coverage includes template/source/date/link formatting, callback data parsing, Telegram Bot API publisher/notifier request shapes and token-safe errors/log redaction with `httpx.MockTransport`, submit modes, authorization, approve/reject/double taps, message edits and edit failures, draft retry and restart deduplication, auto mode, publish-error/restart no-double-post behaviour, aiogram callback handler wiring, settings/env validation, and migration `0004` upgrade/downgrade round-trip.

Run and verify Phase 6 locally (needs PostgreSQL migrated to head; live Telegram needs the three settings below):

```powershell
# apply migration 0004 (or let compose's migrate service do it)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head

# fill these in .env (never commit .env):
# PUBLISHING_MODE=approval
# TELEGRAM_BOT_TOKEN=<token from @BotFather>
# TELEGRAM_CHANNEL_ID=<private test channel numeric id>
# TELEGRAM_APPROVER_IDS=<numeric id of @waitforme313>
.\.venv\Scripts\python.exe -m app.entrypoints.bot
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Offline/DB checks are already covered by `tests/integration/test_phase6.py`: an item moves `ready → pending_approval`, each listed approver gets one draft, unlisted users cannot act, approve creates one publication and publish once, reject blocks publishing, double taps/restarts never add a second post, a publish timeout stays in `sending`, and auto mode publishes once with `approved_by = "auto"`.
4. **Live Telegram check:** completed by the owner on 2026-12-30 — draft delivery with Approve/Reject buttons, approval and single channel publish, and no duplicate post on repeated taps.

## Phase 7 — production

What Phase 7 adds:

- **Production Compose setup** (`compose.yaml`, `Dockerfile`): `restart: unless-stopped` for `db`, `fetcher`, `processor`, `bot` and `backup`; PostgreSQL bound to `127.0.0.1` only; config mounted read-only; persistent `playwright-profiles` volume for IRNA's profile/cookies/cache; Google Chrome installed in the image for IRNA's `browser_channel: chrome`; a `backup` service using the pgvector image; `backups` named volume.
- **Daily database backup and tested restore** (`scripts/backup_db.sh`, `scripts/verify_backup.sh`): custom-format `pg_dump` backups on startup and every `BACKUP_INTERVAL_SECONDS` (default daily), retention via `BACKUP_RETENTION_DAYS` (default 7), and `verify_backup.sh` restores a dump into a throwaway database, checks app tables, pgvector and row counts, then drops it. `tests/integration/test_backup_restore.py` runs real `pg_dump`/`pg_restore` against the integration database and verifies restored rows, Alembic revision and the `vector` extension.
- **Admin alerts** (`app/monitoring.py`, `app/publishing/telegram.py`, migration `0006_alert_states`): the bot cycle evaluates four conditions and sends plain-text Telegram alerts through `TelegramAdminNotifier`:
  - **source silent** — enabled source with no successful fetch for `ALERT_SOURCE_SILENT_SECONDS` (default 7200 s), or an errored source that never succeeded;
  - **items failing** — at least `ALERT_ITEMS_FAILING_THRESHOLD` (default 1) failed items fetched within `ALERT_ITEMS_FAILING_WINDOW_SECONDS` (default 3600 s);
  - **queue growing** — active pipeline items (`new` through `approved`) reach `ALERT_QUEUE_MAX_ITEMS` (default 50) or the oldest active item is at least `ALERT_QUEUE_MAX_AGE_SECONDS` (default 86400 s) old;
  - **spend limit reached** — the current UTC day's recorded output token spend is at or above `AI_DAILY_SPEND_LIMIT_USD`.
  Alerts go to `TELEGRAM_ADMIN_CHAT_IDS` when set, otherwise `TELEGRAM_APPROVER_IDS`. Per-(alert key, chat) send times are persisted in `alert_states` so cooldowns survive restarts; failed sends are not marked and retry next cycle without blocking other alerts/chats. Default cooldown `TELEGRAM_ALERT_COOLDOWN_SECONDS=21600` (6 h).
- **Delay report** (`app/reporting.py`): `python -m app.reporting [--days N]` reports count, min, median, mean, p95 and max of `publications.sent_at - items.fetched_at` for confirmed publications over all time or the last N days. Shared UTC-day/cost helpers moved to `app/core/spend.py` (used by both the write stage and spend-limit alert).
- **VPS guide** (`docs/vps-deployment.md`): deployment, admin chat setup, backup/restore (including tested restore and disaster recovery), delay report, alert table and the 3-day unattended acceptance checklist.
- **Settings/env**: `.env.example` and `.env` key sets remain in sync (42 keys) with `TELEGRAM_ADMIN_CHAT_IDS`, alert thresholds/cooldown and `BACKUP_INTERVAL_SECONDS`/`BACKUP_RETENTION_DAYS`; all app keys are passed through `compose.yaml`.
- **Tests**: new offline coverage for alert detection/thresholds/cooldowns/per-chat retry, bot-cycle alert wiring, spend-limit day keys, Telegram admin notifier, delay report stats/filtering and formatter, migration `0006`, settings validation, and the real backup/restore round trip.

Run and verify Phase 7 locally, then follow [docs/vps-deployment.md](docs/vps-deployment.md) for the VPS and 3-day soak:

```powershell
# apply migration 0006 (adds alert_states)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head

# lint, format check and full offline test suite
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pytest

# fetched_at -> sent_at delay report for confirmed publications
.\.venv\Scripts\python.exe -m app.reporting --days 7
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all tests pass without live network calls (backup/restore uses the local/embedded PostgreSQL `pg_dump`/`pg_restore` binaries).
2. Start the stack on the VPS with `docker compose up -d --build`; confirm `docker compose ps` shows the restart policies and healthy services.
3. Take/verify backups with the commands in [docs/vps-deployment.md](docs/vps-deployment.md); `verify_backup.sh` must print `restore verification OK`.
4. Trigger/observe admin alerts in Telegram and run `python -m app.reporting --days 3` after the 3-day approval-mode run; check the SQL queries in the guide for no lost or double-posted items.
5. Phase 7 is complete only after the 3-day unattended approval-mode run passes on the VPS and the owner approves it.

## Phase M1 — config foundation

What Phase M1 adds (manager bot plan, first implementation phase; no manager bot UI or editing handlers yet):

- **Database-backed config tables** (`app/db/models.py`, migration `0007_config_foundation`): `settings`, immutable `config_versions` snapshots (one active via partial unique index), `prompt_versions` (one active per prompt key), `admins`, append-only `audit_log`, `process_heartbeats`, plus nullable `items.config_version_id` foreign key (`ON DELETE SET NULL`). Downgrade removes them cleanly.
- **One-time idempotent seed** (`app/core/config_service.py`, `python -m app.seed`): seeds editable settings from `.env`, both prompt files into `prompt_versions`, owner/approver roles into `admins` (owner IDs from `TELEGRAM_OWNER_IDS`, falling back to `TELEGRAM_APPROVER_IDS`; existing rows are never overwritten), and one initial config snapshot from `config/sources.yaml`, `config/filters.yaml`, default post template and prompt references. Re-running the seed after DB edits changes nothing. Secrets stay in `.env` and are never written to config tables.
- **Validated, versioned, audited and reversible changes** (`app/core/config_service.py`): `set_setting`, `set_sources`, `set_filters`, `set_template`, `set_prompt`, `activate_prompt_version` and `revert_config_version` validate input before writing, record who/what/old/new/when in `audit_log`, create a new active snapshot (history stays immutable), and roll back by activating a new snapshot with `reverted_from_id`. Invalid or non-editable settings (including secrets) raise `ValueError` and leave the DB unchanged.
- **Runtime config with safe fallback** (`app/core/runtime_config.py`): `load_runtime_config` reads the active snapshot from the DB; on an unseeded/test DB it falls back to DB rows plus env/files so prior behavior and old tests are unchanged. Only editable settings are snapshotted; infrastructure paths/URLs and secrets are re-applied from `.env` validation.
- **Per-cycle reload without restart**: `fetcher`, `processor` and `bot` load the active runtime config at the start of every cycle. Fetcher reloads sources, max age and newly fetched item config pinning; processor rebuilds stages/providers when settings change; bot reloads publishing mode, channel, approvers, admin alert recipients/policy, timeouts, log level and template. Approval callbacks resolve live approvers/channel/template at callback time. All three record `process_heartbeats` (start + each cycle, including errors).
- **One item, one config version**: fetched items store `config_version_id` from the active snapshot. Stages, writing/selection prompts/models, spend limit, publishing mode/channel and post/draft template use the item's pinned snapshot; rows without a pin (legacy/test rows) fall back to the active config or existing constructor defaults.
- **Prompts and provider overrides** (`app/ai/base.py`, `app/ai/nvidia.py`, `app/publishing/templates.py`): per-item prompt text/version/model overrides; `NvidiaProvider` keeps the Lightning `enable_thinking: false` behavior for the effective writing model; post and draft formatting accept template labels (`source_label`, `date_label`, `link_label`) while keeping the existing Persian defaults.
- **Compose/seed wiring** (`compose.yaml`, `.env.example`): `migrate` now runs `alembic -c alembic.ini upgrade head && python -m app.seed`; `TELEGRAM_OWNER_IDS` is documented and passed through.
- **Tests**: 413 total passing (unit + integration). New `tests/integration/test_phase_m1.py` covers seed idempotency/no-overwrite, settings/sources/filters/template/prompt versioning and audit, validation failures leaving the DB unchanged, prompt activate/rollback, snapshot revert, unseeded fallback, per-item pinning through select/write/template after active changes, fetcher/processor/bot per-cycle reload without restart, and heartbeats; migration tests cover the new columns, indexes, check constraint, FK and downgrade round-trip.

Run and verify Phase M1 locally:

```powershell
# apply migration 0007 and seed the DB once (safe to re-run; never overwrites DB edits)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
.\.venv\Scripts\python.exe -m app.seed

# lint, format check and full offline test suite
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pytest
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all 413 tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Confirm `config_versions` has one active row, `settings` has all editable keys (no secrets), `prompt_versions` has active `scoring-v1` and `writing-v1`, and `admins` contains the configured owner ID(s); run `python -m app.seed` again and confirm nothing changes.
4. With the processes running, change a setting through `app.core.config_service` (for example `COLLECTION_MAX_AGE_HOURS` or `NVIDIA_WRITING_MODEL`, actor `owner:<id>`): within the next cycle the fetcher/processor/bot logs and behavior reflect it without a restart, a new `config_versions` row is active, `audit_log` has the old/new values, and `revert_config_version` restores the prior snapshot.
5. Verify old items without a pin keep working, and newly fetched items store `items.config_version_id`; changing the active config afterwards does not alter the prompt/model/template used for an already pinned item.

## Phase M2 — manager bot and monitoring (read-only)

What Phase M2 adds (read-only; no editing, queue operations or publishing actions yet):

- **Separate manager process and token** (`app/entrypoints/manager.py`, `compose.yaml`, `.env.example`): own Telegram bot token `MANAGER_BOT_TOKEN`, process `manager` with `restart: unless-stopped`, long polling, per-cycle runtime config reload and `process_heartbeats` heartbeat. The token stays in `.env`, is never stored in the database and is never sent in chat.
- **Access control** (`app/entrypoints/manager.py`, `Settings.effective_owner_ids`): only numeric owner IDs from `.env` (`TELEGRAM_OWNER_IDS`, falling back to `TELEGRAM_APPROVER_IDS` only when unset), private chats only (`chat.type == "private"` and `chat.id == user.id`). Checked on every message command and every button press; unlisted users, group chats and non-numeric IDs get no response and no database access. Owners cannot be added or removed from chat.
- **Bilingual inline menu** (`app/manager_views.py`): all 11 sections — Status, Queue, Sources, Filters, AI, Prompts, Publishing, Users, Stats, Logs, System — with inline buttons, pagination on list views, a Back button on every view, `/start`, `/menu` and `/cancel`. Persian + English labels and headings. Screens are read-only.
- **Shared monitoring service** (`app/manager_service.py`, repository helpers in `app/db/repositories.py`): every screen is rendered from one read-only snapshot; handlers contain no SQL or business rules.
  - process health from `process_heartbeats` for `fetcher`, `processor`, `bot`, `manager` (running / error / stale / missing, start, last seen, last cycle, last error; older than 15 minutes is stale);
  - queue counts by every `ItemStatus`, active queue count and sending count;
  - per-source `last_success_at` and `last_error` from `sources`;
  - recent failures (failed items or items carrying an error, newest first, paginated);
  - today's posts (confirmed `publications.sent_at` in the current UTC day) and today's token spend (UTC-day `outputs` token sums priced with the active DB prices and daily limit);
  - active config overview: filters, AI models/limits, active prompt versions, publishing mode/channel/approvers/template, admins, and secret flags. Secrets (`JINA_API_KEY`, `NVIDIA_API_KEY`, `TELEGRAM_BOT_TOKEN`, `MANAGER_BOT_TOKEN`, database URL) are shown only as `set / تنظیم‌شده` or `missing / تنظیم‌نشده`; values are never displayed.
- **No schema change**: M2 reads the M1 tables from `0007_config_foundation`; no new Alembic migration.
- **Tests**: 430 total passing (unit + integration). New `tests/unit/test_manager_bot.py` covers menu callbacks/parsing, access control for unlisted users/groups/non-numeric IDs, no response and no database access for unauthorized presses, callback service wiring, error handling, manager startup token/owner checks and session cleanup. New `tests/integration/test_phase_m2.py` covers snapshot values against direct SQL (heartbeats, queue counts, sources, recent failures, today's posts and token cost, admins), all screens and secret redaction, pagination and page clamping, DB config reload without restart, heartbeat running/error recording, and unlisted-user no-op handlers with a real database.

Run and verify Phase M2 locally:

```powershell
# .env: set MANAGER_BOT_TOKEN (from @BotFather) and TELEGRAM_OWNER_IDS=<numeric owner ID>.
# TELEGRAM_APPROVER_IDS is used as the owner fallback only when TELEGRAM_OWNER_IDS is empty.

# migrations + one-time seed (same as M1; safe to re-run)
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
.\.venv\Scripts\python.exe -m app.seed

# lint, format check and full offline test suite
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pytest

# start the manager bot process locally
.\.venv\Scripts\python.exe -m app.entrypoints.manager
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Open the manager bot from the owner Telegram account and send `/start` or `/menu`: the bilingual menu shows all 11 sections. Open Status, Queue, Sources, Stats, Logs and System and compare the numbers with the database (`items` grouped by `status`, `sources.last_success_at/last_error`, `process_heartbeats`, today's `publications.sent_at` and `outputs` token totals); numbers and timestamps must match. Check pagination and Back on Sources/Logs and `/cancel`.
4. From a different Telegram account not listed in `TELEGRAM_OWNER_IDS`/fallback, send `/start` and press menu buttons: no reply, no message edit and no callback answer. Commands/buttons from a group chat are also ignored even for an owner ID.
5. Open AI, Publishing and System: API keys, bot tokens and the database URL/password are never shown; only set/missing. Check logs show no secret values.
6. With the manager process running, change a setting through `app.core.config_service` (for example `NVIDIA_SCORING_MODEL` or `PUBLISHING_MODE`). Re-open the AI/Publishing screen: the new value appears without restarting the manager process, and the config version line reflects the new active snapshot.
7. Confirm the manager process appears in System/Status as `manager: running / فعال` and updates `process_heartbeats.last_seen_at`.

## Phase M3 — operations (pause/resume, queue and sending resolution)

What Phase M3 adds:

- **Schema** (`app/db/models.py`, migration `0008_operations`): `pipeline_controls` (global and per-stage pause flags), append-only `item_history` (item id, timestamp, actor, action, from/to status, JSON details) and `manager_confirmations` (single-use confirmation token with actor, action, entity, created/expires/used timestamps). Downgrade removes all three tables cleanly.
- **Pause and resume, global and per stage** (`app/core/controls.py`, `app/core/control_service.py`, repository helpers, pipeline/entrypoint checks): control keys are `global`, `fetch`, `extract`, `dedupe`, `select`, `write`, `submit`, `notify` and `send`. State is stored in the database, audited (`pipeline.paused` / `pipeline.resumed` with old/new values), reversible by toggling again, and picked up without restart: the runner checks the control before claiming each item, the fetcher checks before collecting each cycle, and the bot cycle skips submit/notify/send when paused (global pauses all of them). The manager process keeps working while paused so the owner can resume or resolve items.
- **Item history and item detail** (`app/db/repositories.py`, pipeline transitions, `app/manager_operations.py`): every item create/transition/failure/defer/approval/rejection/send/manager action writes an item history row. The manager item screen shows status, source, URL, body excerpt, scores, output model/prompt/tokens, publications, and paginated history with actor/action/from→to/details.
- **Failed items** (`app/manager_operations.py`, `app/manager_views.py`): Queue now links to Failed items, Pending approval, Stuck sending and Pause controls lists. Failed items can be viewed and retried: the retry restarts from the furthest safe stage (summary output → `ready`, score → `selected`, embedding → `deduped`, body → `extracted`, otherwise `new`), refuses items that already have a sent publication, and records history plus audit (`item.retried`). Drop moves a failed item to `rejected` only after a single-use confirmation (`item.dropped` audit).
- **Draft decisions** (`app/manager_operations.py` calls the shared `approve_item`/`reject_item`): pending drafts can be approved or rejected from the manager; the transitions stay idempotent, create at most one publication per output/channel, audit `item.approved`/`item.rejected` with the owner actor, and never override a rejection.
- **Resolve `sending` safely** (`app/manager_operations.py`): Mark sent records the publication's `sent_at` and moves the item to `published` without any external call; Resend renders a warning and requires a single-use confirmation. Both require the item to be `sending` with exactly one unsent publication. Resend checks no publication is already sent, holds the item row lock across the external publish call, re-checks state, and marks the publication sent plus the item published; a failed resend keeps the item in `sending` with the error. Confirmations expire after 15 minutes, only the newest confirmation for a given action/item stays usable, and a consumed token is rejected on replay. Combined with the existing unique `(output_id, channel)` publication and `sending` guard, no manager action can cause a double post.
- **UI and access** (`app/entrypoints/manager.py`, `app/manager_views.py`): Status/Queue add operation buttons; controls show per-key pause/resume buttons; item screens show action buttons by status; confirm screens show Confirm and Back/Cancel with bilingual warnings. Every new callback goes through the same owner-ID/private-chat guard before parsing, database access or action. The manager constructs a `TelegramPublisher` from `TELEGRAM_BOT_TOKEN` only for explicitly confirmed resends; secrets and tokens are never displayed and no new settings are required.
- **Tests**: 442 total passing (unit + integration). New `tests/unit/test_manager_operations.py` covers control keys/effective pause, operation callback routes/validation and confirmation screens. New `tests/integration/test_phase_m3.py` covers global/per-stage pause/resume audit and enforcement in runner/fetcher/bot, failed-item inference/retry/drop/refusals, history recording/pagination, idempotent manager approve/reject with audit, mark-sent/resend confirmation replay/expiry/newest-only/single-use behavior, failed resend staying `sending`, concurrent resend row-lock safety, and real callback handler flows with access control.

Run and verify Phase M3 locally:

```powershell
# apply migration 0008
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head

# lint, format check and full offline test suite
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pytest

# start the manager bot process locally (same .env as M2)
.\.venv\Scripts\python.exe -m app.entrypoints.manager
```

Local verification steps:

1. `.\.venv\Scripts\python.exe -m pytest` — all tests pass without network access.
2. `.\.venv\Scripts\ruff.exe check .` and `.\.venv\Scripts\ruff.exe format --check .` — clean.
3. Confirm migration `0008_operations` created `pipeline_controls`, `item_history` and `manager_confirmations`; check `alembic downgrade 0007_config_foundation` removes them and `upgrade head` restores them.
4. Open Queue → Pause controls in the manager: pause global (or one stage), check `pipeline_controls` and `audit_log`, confirm the affected process stops advancing that stage on its next cycle while the manager still answers; resume and confirm work continues. Try `/cancel` and Back navigation.
5. Create/find a failed item: open Queue → Failed items → item; check item detail and history, retry it and confirm the status restarts at the expected stage, history has `item.retried` and `audit_log` has the owner actor. Drop another failed item: confirm is required, cancel leaves state unchanged, confirm moves it to `rejected` and adds `item.dropped`.
6. Open Pending approval → item: approve once (one publication row, status `approved`), double-tap/approve again and confirm still one publication and one `item.approved` audit; reject another draft and confirm approve is refused afterwards.
7. For an item in `sending`: open it, use Mark sent and confirm; check publication `sent_at` set with no Telegram call. For another `sending` item use Resend: confirm screen warning appears, Back/Cancel invalidates it, Confirm posts once and moves to `published`; pressing the same confirm again is rejected with no second post. Check `item_history` and `audit_log` entries for owner actor.
8. From an unlisted account/group press any new button/confirm: no reply, no edit, no database change.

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
compose.yaml                     db (pgvector/pgvector:1.0.0-pg18), migrate, fetcher, processor, bot, manager, backup
alembic.ini                      Alembic config (URL comes from DATABASE_URL)
config/sources.yaml              approved MVP sources (all enabled) plus opt-in disabled google-news-en
config/filters.yaml              Phase 4 keywords and dedupe/selection thresholds
.github/workflows/ci.yml         lint + format check + migrate + tests with a pgvector service
app/core/                        statuses, settings, UTC logging, filters config loader, categories, shared spend helpers, runtime config loader, config change/audit service, pipeline controls/pause service
app/db/                          SQLAlchemy models, session helpers, repositories, decode cache, Alembic migrations (0001_initial, 0002_google_news_links, 0003_outputs_created_at, 0004_approval_notifications, 0005_item_embedding_tag, 0006_alert_states, 0007_config_foundation, 0008_operations)
app/sources/                     source config loader, SourceAdapter, FakeSource, RSS/Google News/Playwright adapters, URL normalizer
app/extraction.py                robots-aware page fetcher, per-site delay, trafilatura text extraction
app/ai/                          AI provider interfaces, FakeAIProvider, NVIDIA scoring/writing/embedding provider, Jina embeddings provider, composite chat+embedding router, versioned prompts/ (scoring_v1, writing_v1), writing validation
app/publishing/                  Publisher/DraftNotifier/AdminNotifier interfaces and fakes, Telegram publisher/draft notifier/admin notifier, message templates and callback data helpers
app/pipeline/                    stages (extraction, dedupe, selection, Persian writing with spend cap, submission in approval/auto mode), draft notifications, similarity helpers, runner, collection, approve/reject/decision callback, two-phase send
app/monitoring.py                Phase 7 admin alert detection and cooldown-deduplicated sending
app/reporting.py                 Phase 7 fetched_at -> sent_at delay report and CLI
app/manager_service.py           Phase M2 read-only manager monitoring service (snapshot from DB/runtime config)
app/manager_operations.py        Phase M3 shared service for pause/queue/approval/sending operations, confirmations and item history
app/manager_views.py             Phase M2/M3 bilingual manager menu/screen rendering, operations lists/actions/confirm screens, pagination and callback parsing
app/seed.py                      idempotent one-time config seed CLI (`python -m app.seed`)
app/entrypoints/                 fetcher (collection loop), processor (extraction/dedupe/selection/writing loop), bot (aiogram approval callbacks + submit/notify/publish + admin alert cycle), manager (owner monitoring + operations bot); all reload DB runtime config per cycle
docs/vps-deployment.md           Phase 7 VPS deployment, backups/restore test, alerts, delay report and 3-day soak checklist
scripts/backup_db.sh             daily PostgreSQL backup loop for the Compose backup service
scripts/verify_backup.sh         tested restore into a throwaway database (tables, pgvector, row counts)
tests/unit/                      status, settings, filters, scoring, writing, similarity, NVIDIA/Jina/composite providers, sources config, URLs, RSS/Google News/Playwright adapters, extraction/robots, processor/fetcher/bot loops, manager bot access/menu/handlers and operations routes/confirmation screens, Telegram publisher/notifier/admin notifier and templates, fakes, logging, reporting, Phase 5 sample-shape tests
tests/integration/               real PostgreSQL tests (journey, retries, approval, send, repositories, collection, Google News cache, extraction, dedupe, selection, Persian writing/spend cap, Phase 4 labelled-set evaluation, Phase 6 approval/publishing no-double-post, Phase 7 alerts/report/backup-restore, Phase M1 config seed/versioning/reload/pinning/heartbeats, Phase M2 manager monitoring/pagination/secret redaction/access control, Phase M3 controls/failed retry-drop/history/approval/sending confirmations/no-double-post, migrations)
tests/fixtures/google_news/      saved Google News RSS, wrapper page and batchexecute fixtures (no live network in tests)
tests/fixtures/extraction/       saved article HTML fixture for trafilatura extraction tests
tests/fixtures/phase4/           Phase 4 labelled set (20 post, 20 skip, duplicate pairs)
tests/fixtures/phase5/           Phase 5 30-article Persian writing review sample fixture
tests/phase4_support.py          deterministic bilingual concept embeddings for the offline labelled-set evaluation
tests/test_phase0_source_check.py unit tests for the Phase 0 probe's parsing/robots/marker logic
docs/phase-0-source-check.md     report: table, rules/terms, approved source list, MVP settings
docs/phase-0-source-check.json   raw probe output (checked_at 2026-12-26T17:46:57Z)
docs/phase-5-review-sample.md    30 generated Persian outputs for review by a Persian speaker (pending)
scripts/phase0_source_check.py   stdlib-only probe (feeds, sample article pages, robots.txt, terms pages)
scripts/phase5_review_sample.py  manual live generator for the Phase 5 30-output review sample
scripts/check_jina_embeddings.py  manual live Jina model/dimension/cosine check (reads .env)
```
