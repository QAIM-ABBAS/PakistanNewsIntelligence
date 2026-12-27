# Phase 0 — Source check

> **Phase 0 approved by the owner on 2026-12-27. The source list below is final for the MVP:**
> - **Full sources:** Mehr (fa), Tasnim (fa), IRIB News (fa), Khabar Online (fa), Dawn (en, feed text only)
> - **Feed-only:** IRNA, ISNA (no page scraping; never invent missing text)
> - **Excluded for now:** BBC, Al Jazeera, Google News, Khabarfarsi, Fars
> - **No paid news APIs or workarounds** in the MVP.
> - **MVP publishing:** private test channel only, approval mode on; NVIDIA API fine for testing with the provider kept swappable; run from the owner's PC, VPS in Phase 7.
>
> Encoded in [`config/sources.yaml`](../config/sources.yaml) (each source has an `enabled` flag; excluded sources are listed only as comments).

- **Checked:** 2026-12-26, 17:20–17:50 UTC
- **From:** the owner's Windows PC (Python 3.13.7) — **not the target server** (there is none yet). Traffic left through the PC's Arman VPN (TUN mode, fake-IP DNS `198.18.x`); egress location is not known.
- **Raw data:** [`phase-0-source-check.json`](phase-0-source-check.json) (`checked_at: 2026-12-26T17:46:57Z`), produced by [`scripts/phase0_source_check.py`](../scripts/phase0_source_check.py).
- **Caveat:** rerun the probe from the VPS when it exists (Phase 7 at the latest, ideally earlier). Reachability, bot blocks and redirects can differ by network. Tasnim's main domain, Fars, Dawn's HTML pages and Google News are the rows most likely to change.

## How the check was done

For each candidate source the probe:

1. Fetched each feed URL with a desktop-browser User-Agent, 25 s timeout, redirects followed; parsed RSS/Atom and measured how much text each item carries (median of the larger of description / `content:encoded`).
2. Fetched the first 2–3 items as article pages (1 s apart), followed redirects, counted text inside `<p>` elements and scanned for block/paywall/JS-interstitial markers.
3. Read `robots.txt` for `User-agent: *` (longest-match) against the feed path and the sampled article paths.
4. Read the terms / RSS-help pages listed per source and extracted the relevant clauses.

No login, CAPTCHA solving, paywall bypass or proxy rotation was used. `curl` (Windows schannel) failed TLS on several hosts, so Python/OpenSSL was used for every request.

## Feed and content

| # | Source (lang) | Feed URL as tested | Feed | Text carried by the feed | Publisher link → article page | Blocks seen |
|---|---|---|---|---|---|---|
| 1 | Khabarfarsi (fa) | `https://khabarfarsi.com/rss/top` | OK, 10 items | summary, median ≈162 chars | Links go to khabarfarsi's own page (`/u/<id>`), not the original outlet; that page carries full text (14k–17k chars) and names the original outlet in its title | none |
| 2 | Google News (fa) | `https://news.google.com/rss/search?q=پاکستان&hl=fa&gl=IR&ceid=IR:fa` | OK, 100 items (includes old items; oldest sampled 2021-10-22) | headline + source, median ≈95 chars | **No.** Links are `news.google.com/rss/articles/…` JS wrappers with no HTTP redirect (page text: "Google News"); one wrapper request returned **429** | 429 once |
| 3 | Google News (en) | `https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en` | OK, 102 items (oldest sampled: 2026-12-01) | headline + source, median ≈85 chars | **No**, same JS wrapper | none this run |
| 4 | Dawn (en) | `https://www.dawn.com/feeds/home` · `https://www.dawn.com/feeds/world` | OK, 28 / 30 items | **Full article text in the feed**, median ≈4,249 / 2,857 chars (`description` + `content:encoded`) | Links are real `dawn.com/news/…` URLs, but **every HTML page returned 403** (homepage, terms page, 2 articles; several header sets) while feed paths return 200 | 403 on all HTML |
| 5 | BBC News English | `https://feeds.bbci.co.uk/news/world/asia/rss.xml` · `…/news/world/rss.xml` | OK, 19 / 27 items | headline + short summary, median ≈101 / 114 | Links resolve to `bbc.co.uk`; full article text on page (≈2.7k–3.0k chars in `<p>`) | none |
| 6 | BBC Persian | `https://feeds.bbci.co.uk/persian/rss.xml` | OK, 27 items | summary, median ≈244 | Links resolve to `bbc.com`/`bbc.co.uk`; article full text (≈4.7k chars); a live page gave only 583 chars | none |
| 7 | BBC Urdu | `https://feeds.bbci.co.uk/urdu/rss.xml` | OK, 22 items | summary, median ≈239 | Links resolve; full text (≈1.2k–13k chars) | none |
| 8 | Al Jazeera English | `https://www.aljazeera.com/xml/rss/all.xml` | OK, 25 items (mixes articles and videos) | headline + short summary, median ≈115 | Links resolve; `/news/` articles carry full text (≈2.4k–5.2k chars, longform 28k), no blocks; `/video/` pages have no article body | none |
| 9 | Al Jazeera Persian | — | — | — | No Persian web edition found (`aljazeerapersian.net` refused connection, `aljazeera.net/persian` → 404; only unofficial Telegram channels) | — |
| 10 | IRNA (fa) | `https://www.irna.ir/rss` | OK, 30 items | summary, median ≈200 (max 366) | Link URL is `irna.ir/news/…`, but plain HTTP gets a **JS interstitial** ("Transferring to the website…", 70 chars of text, 0 article text), same for `/fa/rss` page | JS interstitial |
| 11 | IRNA English | `https://en.irna.ir/rss` | OK, 30 items | summary, median ≈206 | Same JS interstitial | JS interstitial |
| 12 | ISNA (fa) | `https://www.isna.ir/rss` | OK, 30 items | summary, median ≈188 | Same JS interstitial | JS interstitial |
| 13 | ISNA English | `https://en.isna.ir/rss` | OK, 30 items | summary, median ≈223 | Same JS interstitial | JS interstitial |
| 14 | Mehr News (fa) | `https://www.mehrnews.com/rss` | OK, 30 items | summary, median ≈163 | Links resolve; **full text on page** (≈0.8k–4.8k chars) | none |
| 15 | Mehr News English | `https://en.mehrnews.com/rss` | OK, 30 items | summary, median ≈206 | Links resolve; full text (≈0.4k–2k chars) | none |
| 16 | Tasnim (fa) — via `tasnimnews.ir` | `https://www.tasnimnews.ir/fa/rss/feed/0/0/8/1/TopStories` | OK, 25 items | headline, median ≈104 | Links resolve; **full text on page** (≈3.0k–5.2k chars) | none |
| 17 | Tasnim English — via `tasnimnews.ir` | `https://www.tasnimnews.ir/en/rss/feed/0/0/8/1/TopStories` | OK, 25 items | summary, median ≈262 | Links resolve; full text (≈1.1k–1.4k chars) | none |
| 18 | Fars News (fa / en) | `https://farsnews.ir/rss` (404 or SPA HTML) · `https://www.farsnews.ir/rss` (TLS cert hostname mismatch) · `https://english.farsnews.ir/rss` (connection refused) | **no working feed** | — | Apex homepage loads (SPA, no RSS links); `/rss`, `/RSS`, `/fa/rss` return a 4.9 KB HTML app shell | 404, TLS mismatch, refused |
| 19 | IRIB News (fa) | `https://www.irib-news.ir/fa/rss/allnews` (`iribnews.ir` redirects here) | OK, **100 items** | summary, median ≈128 | Links resolve; **full text on page** (≈0.9k–3.8k chars). Item URLs contain raw Persian characters — must be percent-encoded | none |
| 20 | Khabar Online (fa) | `https://www.khabaronline.ir/feeds/` | OK, 30 items | summary, median ≈156 | `<link>` is a `/tiny/news-N` redirector with unstable targets across runs (404 once; redirected to `www.sciencealert.com` once; resolved to khabaronline once). `<guid>` holds the real `/news/N/slug`, which returns **full text** (≈1.7k–5.3k chars) | none on `/guid` URLs |

## Rules and verdict

| # | Source | `robots.txt` for `*` | Terms / licence | Verdict |
|---|---|---|---|---|
| 1 | Khabarfarsi | Allows `/rss/top`, `/u/*`; 3 rules | No terms page (`/terms`, `/rules` → 404; only About and Privacy). It is an aggregator republishing other outlets' text, so copyright stays with the originals. Feed items have **no date field** | **Hold** — redundant with direct agencies, no dates, third-party copyright |
| 2–3 | Google News | `Disallow: /` except `/home`, `/topics`, `/publications`, `/stories`, `/swg`, `/about` — **`/rss/*` is disallowed for `*`** | Google Terms of Service: no automated access "in violation of the machine-readable instructions on our web pages (for example, robots.txt…)" | **Exclude (recommended)** |
| 4 | Dawn | Allows `/feeds/home`, `/feeds/world`, `/news/*` (disallows `/print`, some author/archive/search paths) | Terms page (`/terms`) returned **403** from this PC — **not verified** | **Include, feed-only** (no page fetch needed); verify terms from the VPS |
| 5 | BBC English | Feed and article paths are allowed, and `feeds.bbci.co.uk/robots.txt` only lists a few disallowed paths. **But** `www.bbc.com/robots.txt` header: "Please use our site like a human, not a robot… No scraping, crawling, or systematic extraction of content · No use of BBC content … for AI models … RAG … No using BBC content to create summaries for your own use" | BBC Global Terms of Use: content is for "personal, non-commercial use" only; non-commercial use "does not include the use of Content … in connection with the development, training, fine tuning, or grounding of any software program, model, algorithm, artificial intelligence system…"; using "robots, spiders, scripts, or any tool or process designed to data mine or scrape the Content … using automated means" is a breach | **Exclude** |
| 6–7 | BBC Persian / BBC Urdu | `www.bbc.com/robots.txt` applies to the whole host including `/persian` and `/urdu` | Same BBC terms (our bot + AI summaries fall outside them) | **Exclude** (Urdu is also outside the current output scope) |
| 8 | Al Jazeera English | Allows the feed and article paths (disallows `/api`, `/search`, tracking query params) | Terms and Conditions: access "only for your own personal, non-commercial use"; no copying/reproducing/storing without written permission; no "spider, scraper, bot or other automated technology … to access, copy, view or record any portion of the Service"; no automated analysis of content | **Exclude (recommended)** — conflicts with automated collection and AI summaries; needs written permission |
| 9 | Al Jazeera Persian | — | — | **N/A** — no such edition |
| 10–13 | IRNA, ISNA (fa / en) | Allow `/rss` and `/news/*`; ISNA also disallows `/search`, `/print`, `/redirect/share`; IRNA disallows `/search`, `/admin`, `/login`, … | No terms/RSS usage page found (IRNA site pages sit behind the same JS interstitial) | **Optional, feed-only** — RSS summaries only; no page text over plain HTTP |
| 14–15 | Mehr News (fa / en) | Only `/search` disallowed | RSS help page (`/rss-help`) lists the feeds for readers; no explicit licence text found | **Include** |
| 16–17 | Tasnim (fa / en) | `Allow: /`, only `/*/search*` disallowed | RSS page states: "All Content by Tasnim News Agency is licensed under a Creative Commons Attribution 4.0 International License" (CC BY 4.0) | **Include** — clearest licence of the set |
| 18 | Fars News | `/rss` allowed by robots, but no feed exists | No terms page reachable | **Exclude** — no working feed |
| 19 | IRIB News | Allows feeds and `/fa/news/*`; disallows admin/print/archive/search/files paths | RSS page footer: all rights belong to IRIB (خبرگزاری صدا و سیما) and "unlawful use … is prosecuted" — no open licence | **Include** (attribution + link only) |
| 20 | Khabar Online | Allows `/feeds/` and `/news/*`; disallows admin/search/archive-style paths | No terms page found (`/rss-help` is itself a feed) | **Include** — canonical URL from `<guid>`, not `<link>` |

## Notes on individual sources

- **Tasnim:** `tasnimnews.com` is unreachable from this PC (connection refused); the `tasnimnews.ir` mirror works and the feeds are there. Do **not** use `/en/rss/feed/0/8/0/top-stories` — it silently redirects to the Persian feed. Use the `/en/rss/feed/0/0/8/1/TopStories` URL in the table.
- **Khabar Online:** build the item URL from `<guid>` (`/news/<id>/<slug>`). The `<link>` (`/tiny/news-N`) is a redirector that once sent the probe to an unrelated English article and once returned 404.
- **IRIB News:** item links contain unencoded Persian characters; percent-encode before requesting.
- **Dawn:** the feed alone is enough: every item carries the full article text (`description` and `content:encoded` both hold it). Article pages and even the homepage/terms page are 403 from this PC.
- **Google News:** the feeds are not date-limited (oldest sampled item: 2021-10-22 in the fa feed, 2026-12-01 in the en feed), so a `when:` query filter would be needed. Resolving the article links needs Google's JS/batchexecute decoding workaround, which we would rather not build on a path that robots.txt disallows anyway.
- **IRNA / ISNA:** the interstitial is a static "Transferring to the website…" page with 0 article text; plain HTTP clients never see the article. Their RSS summaries (≈200 chars) are the only text available without executing JavaScript.
- **Khabarfarsi:** 10 items, no `<pubDate>` at all, and pages are aggregator copies (`khabarfarsi.com/u/<id>`, e.g. "… - ایلنا", "… - خبرگزاری تسنیم").
- **Al Jazeera English:** the `all.xml` feed mixes `/news/`, `/features/` and `/video/` items. Text articles are fully readable on the page; videos have no article body.

## Source list — approved by owner (2026-12-27), final for the MVP

**Include in Phase 2**

| Source | Lang | Feed(s) | Content strategy | Licence / terms note |
|---|---|---|---|---|
| Mehr News | fa | `https://www.mehrnews.com/rss` | RSS summary → page fetch for full text | RSS help page exists; no explicit licence text |
| Tasnim | fa | `https://www.tasnimnews.ir/fa/rss/feed/0/0/8/1/TopStories` | RSS headline → page fetch for full text | CC BY 4.0 |
| IRIB News | fa | `https://www.irib-news.ir/fa/rss/allnews` | RSS summary → page fetch for full text | All rights reserved (attribution + link only) |
| Khabar Online | fa | `https://www.khabaronline.ir/feeds/` | `<guid>` URL → page fetch for full text | No terms page found (attribution + link only) |
| Dawn | en | `https://www.dawn.com/feeds/home` and `…/feeds/world` | Full text already in the feed; **no page fetch** | Terms page 403 from this PC — to verify from the VPS |

**Feed-only (approved: no page fetching, RSS text only):**

| Source | Lang | Feed | Effect |
|---|---|---|---|
| IRNA | fa | `https://www.irna.ir/rss` | Items carry an ≈200-char summary; articles need JS, so expect headline-only handling in Phase 3/5 |
| ISNA | fa | `https://www.isna.ir/rss` | Same |

**Not in the MVP (excluded for now; tested and available if wanted later):** English editions of Mehr, Tasnim, IRNA and ISNA, BBC (en/fa/ur), Al Jazeera English, Google News (fa/en), Fars News (fa/en), Khabarfarsi. Al Jazeera Persian does not exist.

## MVP settings agreed with the owner (2026-12-27)

| Topic | Decision |
|---|---|
| Source list | Final for the MVP as above; change via `config/sources.yaml` `enabled` flags |
| Publishing | Private test channel only, approval mode on |
| AI provider | NVIDIA API (owner's key) for testing; provider kept swappable |
| Run on | Owner's PC for now; VPS in Phase 7 |
| Paid APIs / workarounds | None in the MVP |

## Original questions to the owner (answered 2026-12-27)

The list above reflects the owner's answers: recommended list approved; IRNA and ISNA included as feed-only; BBC, Al Jazeera, Google News, Khabarfarsi and Fars excluded; Dawn kept (terms page to re-check from the VPS/browser); no extra English sources added for now.

## Reproduce

```powershell
# from the repo root (~3 minutes; writes the JSON and prints a summary)
python scripts/phase0_source_check.py --out docs/phase-0-source-check.json

# probe unit tests (no network)
python -m unittest discover -s tests -p "test_*.py"
```
