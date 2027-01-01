# Manager Bot: Build Plan

## Instructions for the AI agent
- Read the existing code and PLAN.md first. Reuse the current structure; do not rewrite the pipeline.
- Build ONE phase at a time. Each ends with tests, README update, commit, verification steps, then wait for approval.
- All schema changes go through Alembic. Verify library APIs in their docs.

## Goal
A second Telegram bot (own token, own process `manager`) from which the owner views and controls the whole system.

## Rules
1. Only allowed **numeric Telegram user IDs**, private chats only. Ignore everyone else. Check on every message and button press.
2. Owner IDs come from `.env`, so the bot cannot lock the owner out or add owners.
3. The database is the source of truth for runtime settings. YAML and prompt files only seed it once.
4. All processes pick up changes without restart, at the start of a cycle. One item uses one config version throughout.
5. Every change is validated, versioned, logged (who, what, old, new, when) and reversible.
6. Dangerous actions need a confirm button: delete, auto mode, channel change, purge, bulk approve.
7. Secrets (bot tokens, API keys, DB password) stay in `.env`. Never show or accept them in chat; show only "set / missing".
8. No shell, SQL or code execution from the bot, and no Docker socket access.
9. Source URLs: http/https only, reject private and local addresses, including after redirects.
10. The bot calls a shared service layer. No database queries or business rules in handlers.
11. The publisher blocklist and robots.txt checks cannot be turned off from the bot.

## Menu
Status, Queue, Sources, Filters, AI, Prompts, Publishing, Users, Stats, Logs, System.
Use inline buttons, pagination, a Back button and /cancel. Long text such as prompts is sent and received as a .txt file.

## Phases

### Phase M0: Audit (no code)
List every setting now in `.env`, YAML, prompt files and code. Mark each: editable from bot, read-only, or secret. Propose tables and the reload method.
**Done when:** the owner approves the list.

### Phase M1: Config foundation
Tables: settings, config_versions, prompt_versions, admins, audit_log, process_heartbeats. Seed from current files. Move fetcher, processor and bot to read config from the database.
**Done when:** behavior is unchanged, all old tests pass, and a changed setting applies without restart.

### Phase M2: Bot and monitoring (read-only)
Access control, menu, process health, queue counts by status, per-source last success and error, recent failures, today's posts and token spend.
**Done when:** an unlisted user gets nothing and the numbers match the database.

### Phase M3: Operations
Pause and resume (global and per stage), retry or drop failed items, view an item and its history, approve or reject drafts, resolve items stuck in `sending` (mark sent or resend, with confirm).
**Done when:** no action can cause a double post.

### Phase M4: Sources and filters
Add, edit, enable, disable and test a source before saving. Edit keywords, categories, importance threshold, dedupe threshold, maximum age. "Test on last 100 items" preview before saving a filter.
**Done when:** a bad source or filter is rejected or can be rolled back.

### Phase M5: AI and writing
Choose provider and model per task (embedding, selection, writing) from configured providers. Edit prompts with a test run on a real item, then activate or roll back. Set daily spend limit and message template.
Changing the embedding model must not compare old and new vectors: warn and re-embed the dedupe window.
**Done when:** every output records its model and prompt version.

### Phase M6: Publishing, users and stats
Change the channel (verify the bot is admin and send a test post first), approval or auto mode, draft cap, quiet hours. Manage approvers with roles: owner and approver. Daily and weekly stats, alerts to the owner.
**Done when:** a removed approver can no longer act on old draft buttons.

### Phase M7: Hardening
Security tests for access control and URL checks, audit log view, config export and import without secrets, backup of new tables, deploy.
**Done when:** it runs 2 days with config changes made only from the bot.

## Ask the owner before starting
- Who is the owner (numeric ID)?
- Bot interface language: Persian, English or both?
- One channel only, or multiple channels later?
