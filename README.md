# Pakistan News Agent

Collect Pakistan-related news from Iranian and international sources, remove duplicates, keep the important items, write a Persian title and short summary, get human approval in Telegram, and post to the channel.

- Full build plan: [PLAN.md](PLAN.md)
- Phase 0 report (source check, results table, proposed source list): [docs/phase-0-source-check.md](docs/phase-0-source-check.md)

## Status

| Phase | State |
|---|---|
| 0 — Source check | **Done and approved by the owner (2026-12-27)** |
| 1 — Foundation | Not started |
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

## Phase 0 — source check

The probe and its unit tests need only Python 3.13's standard library (no venv or pip installs yet).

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
docs/phase-0-source-check.md     report: table, rules/terms, approved source list, MVP settings
docs/phase-0-source-check.json   raw probe output (checked_at 2026-12-26T17:46:57Z)
scripts/phase0_source_check.py   stdlib-only probe (feeds, sample article pages, robots.txt, terms pages)
tests/test_phase0_source_check.py unit tests for the probe's parsing/robots/marker logic
```
