# Phase 7 — VPS deployment and operations

This guide covers the production VPS run for the Pakistan News Agent. The stack is
the same single codebase/database with three long-running processes (`fetcher`,
`processor`, `bot`) plus the PostgreSQL container, one-shot `migrate` service and
the daily `backup` service (all in `compose.yaml`).

## Prerequisites

- Linux VPS (x86_64 for Google Chrome, which the IRNA Playwright source uses with
  `browser_channel: chrome`).
- Docker Engine with the Docker Compose plugin (`docker compose version`).
- Git.
- A clone of this repository on the VPS.
- Outbound network access from the VPS to:
  - the enabled news sources (Dawn RSS and IRNA),
  - `integrate.api.nvidia.com` (scoring/writing),
  - `api.jina.ai` (embeddings),
  - `api.telegram.org` (bot drafts, publishing, admin alerts).

## 1. Configure `.env`

```bash
cp .env.example .env
```

Edit `.env` (never commit it) and set at least:

- `POSTGRES_USER`, `POSTGRES_PASSWORD` (use a strong password), `POSTGRES_DB`.
  Inside Compose, `DATABASE_URL` is built from these values automatically.
- `NVIDIA_API_KEY`, `JINA_API_KEY`.
- `PUBLISHING_MODE=approval`.
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, `TELEGRAM_APPROVER_IDS` (the
  owner's numeric Telegram user ID).
- `TELEGRAM_ADMIN_CHAT_IDS` for admin alerts (comma-separated numeric chat IDs;
  users or groups). If left blank, alerts are sent to `TELEGRAM_APPROVER_IDS`.
- Alert thresholds if the defaults do not fit: `TELEGRAM_ALERT_COOLDOWN_SECONDS`
  (default 21600 = 6 h), `ALERT_SOURCE_SILENT_SECONDS` (7200 = 2 h),
  `ALERT_ITEMS_FAILING_WINDOW_SECONDS` (3600 = 1 h),
  `ALERT_ITEMS_FAILING_THRESHOLD` (1),
  `ALERT_QUEUE_MAX_ITEMS` (50), `ALERT_QUEUE_MAX_AGE_SECONDS` (86400 = 24 h).
- Backup settings if desired: `BACKUP_INTERVAL_SECONDS` (86400 = daily),
  `BACKUP_RETENTION_DAYS` (7).

The owner's Telegram account must have started a private chat with the bot so
private admin/draft messages can be delivered.

## 2. Start the stack

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=100 migrate fetcher processor bot backup
```

`migrate` runs `alembic upgrade head` once and exits. `fetcher`, `processor`,
`bot`, `db` and `backup` use `restart: unless-stopped`, so Docker restarts them
after a crash or VPS reboot.

What the Compose setup provides:

- PostgreSQL is bound only to `127.0.0.1` on the host (not publicly exposed).
- The IRNA Playwright profile/cookies/cache persist in the
  `playwright-profiles` named volume.
- The image installs Google Chrome for the IRNA `browser_channel: chrome` source.
- `config/` is mounted read-only into the app processes.
- The `backup` service stores custom-format dumps in the `backups` named volume.

## 3. Backups and tested restore

The `backup` service takes a backup immediately on startup, then every
`BACKUP_INTERVAL_SECONDS` (default daily), and deletes dumps older than
`BACKUP_RETENTION_DAYS`. Dumps are written as
`/backups/<database>_<UTC timestamp>.dump` inside the `backups` volume.

Take a manual backup any time:

```bash
docker compose exec backup sh /scripts/backup_db.sh --once
```

List backups:

```bash
docker compose exec backup sh -c 'ls -lh /backups'
```

Test restoring the latest backup into a throwaway database (the throwaway
database is dropped afterwards):

```bash
docker compose exec backup sh -c \
  'sh /scripts/verify_backup.sh "/backups/$(ls -1t /backups/*.dump | head -n 1)"'
```

The restore check verifies that the dump restores with `pg_restore --exit-on-error`,
that the application tables exist, that the pgvector extension is present and
that core row counts can be read. Run this after deployment and at least once
during the 3-day soak.

### Disaster recovery restore (destructive — test first)

Stop the app processes, recreate the database, restore the chosen dump, then
start the stack again. Replace `news` and `pakistan_news` if you changed
`POSTGRES_USER`/`POSTGRES_DB`:

```bash
docker compose stop fetcher processor bot
docker compose exec -T db psql -U news -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE IF EXISTS pakistan_news WITH (FORCE);'
docker compose exec -T db psql -U news -d postgres -v ON_ERROR_STOP=1 \
  -c 'CREATE DATABASE pakistan_news;'
docker compose run --rm --no-deps --entrypoint sh backup -c \
  'pg_restore --no-owner --no-privileges --exit-on-error \
   --dbname="$PGDATABASE" /backups/<file>.dump'
docker compose up -d
```

## 4. Admin alerts

The `bot` process checks these conditions each cycle and sends one plain-text
Telegram alert per condition/chat, with a persisted per-chat cooldown in the
`alert_states` table (migration `0006_alert_states`) so restarts do not spam:

| Alert | Condition |
|---|---|
| Source silent | An enabled source has no successful fetch for `ALERT_SOURCE_SILENT_SECONDS` (or has an error and never succeeded). Fresh sources with no error yet do not alert. |
| Items failing | At least `ALERT_ITEMS_FAILING_THRESHOLD` failed items were fetched within `ALERT_ITEMS_FAILING_WINDOW_SECONDS`. |
| Queue growing | Active pipeline items (`new` through `approved`, excluding `sending`/terminal) reach `ALERT_QUEUE_MAX_ITEMS`, or the oldest active item is at least `ALERT_QUEUE_MAX_AGE_SECONDS` old. |
| Spend limit reached | Today's (UTC) recorded output token spend is at or above `AI_DAILY_SPEND_LIMIT_USD`. A new UTC day uses a new alert key so the new day's cap can alert immediately. |

Alert recipients are `TELEGRAM_ADMIN_CHAT_IDS` when set, otherwise
`TELEGRAM_APPROVER_IDS`. A failed send is not marked sent and is retried on the
next bot cycle without blocking other chats/alerts.

## 5. Delay report

Measure `items.fetched_at` to `publications.sent_at` for confirmed posts:

```bash
docker compose exec -T processor python -m app.reporting --days 7
# or all sent items:
docker compose exec -T processor python -m app.reporting
```

Output includes count, min, median, mean, p95 and max delay in minutes.

## 6. Three-day unattended acceptance run

Keep `PUBLISHING_MODE=approval` and leave the stack running unattended for 3
days while approving/rejecting drafts normally. At the end, verify:

1. `docker compose ps` shows `db`, `fetcher`, `processor`, `bot` and `backup`
   running (with restart counts stable) and no crash loops.
2. The latest backups exist and `verify_backup.sh` passes as shown above.
3. `python -m app.reporting --days 3` shows sent items with no missing delays.
4. Check for lost or double-posted items in PostgreSQL:

```bash
# Status distribution (FAILED and stuck SENDING should be investigated).
docker compose exec -T db psql -U news -d pakistan_news -c \
  "SELECT status, count(*) FROM items GROUP BY status ORDER BY status;"

# Published items must have a confirmed publication message id and sent_at.
docker compose exec -T db psql -U news -d pakistan_news -c \
  "SELECT i.id FROM items i
   JOIN outputs o ON o.item_id = i.id
   LEFT JOIN publications p ON p.output_id = o.id
   WHERE i.status = 'published'
     AND (p.message_id IS NULL OR p.sent_at IS NULL);"

# Duplicate channel message ids (must return zero rows).
docker compose exec -T db psql -U news -d pakistan_news -c \
  "SELECT channel, message_id, count(*) FROM publications
   WHERE message_id IS NOT NULL GROUP BY channel, message_id
   HAVING count(*) > 1;"

# Items stuck in sending (must be reviewed manually; never auto-resent).
docker compose exec -T db psql -U news -d pakistan_news -c \
  "SELECT id, source_id, last_error FROM items WHERE status = 'sending';"
```

5. Confirm admin alerts arrive when a condition is active (for example by
   temporarily lowering a threshold in `.env` and recreating `bot`, then
   restoring the threshold). Check `docker compose logs --tail=100 bot` for
   `admin alert ... sent` / `failed` lines.
