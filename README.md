# Project Sourcing & Scoring Tool

A personal, local-first tool that ingests project listings and market signals (open-source
bounties, ML competitions, build requests, tools-for-sale, competitions) from multiple free
sources into one **deduplicated** SQLite dataset, auto-classifies and dual-prices them (₹/$),
then runs an **AI analysis pass** that turns each raw listing into a concrete *build spec*,
effort estimate, and value-per-effort **ROI score** — and ranks what's worth building next.

Built phase-by-phase against [`build-plan.md`](build-plan.md), to the spec in
[`project-sourcing-tool-PRD-v2.md`](project-sourcing-tool-PRD-v2.md). See
[`ARCHITECTURE.md`](ARCHITECTURE.md) for how the pieces fit together.

## Status

The MVP is **complete**: ingestion → dedup → currency → classification → AI analysis → ROI
scoring → recommendations, surfaced through the Market Radar UI and a per-opportunity detail
page. See [`REMAINING.md`](REMAINING.md) for keys to add and what's deferred post-MVP.

| Stage | Scope | State |
|---|---|---|
| Ingest | Schema, §8 dedup + provenance, currency (§11), Kaggle/GitHub/HN sources | ✅ done |
| Classify | Opportunity model — signals/domains/tech tags + relevance gate | ✅ done |
| Triage | Personal status (§12), listing lifecycle (§13) | ✅ done |
| Analyze (8) | LLM turns each listing into a build spec, effort estimate + sub-ratings | ✅ done |
| Score (9) | Deterministic value-per-effort `opportunity_score` (0–100), no LLM | ✅ done |
| Recommend (10) | Ranked "what to build next" buckets (quick wins, value/hour, showcase…) | ✅ done |
| Radar UI (11) | Market-signal tabs, domain chips, score/effort/difficulty filters, sort | ✅ done |
| Detail (12) | Per-opportunity page: build spec, stack, ratings, price evidence, siblings | ✅ done |

> **AI analysis is the intended final experience**, but it's optional for ingestion: with no
> LLM key, `scrape`/`show`/`serve` work fully and items simply stay unscored. Add a free Groq
> key and run `analyze` to unlock the build specs and scores (see Quick start).

> Phase 2 was originally specced as "Algora source + dedup". Algora no longer
> exposes a usable public bounty feed (verified live), so the dedup engine is built
> and proven **source-agnostically** — deterministic offline fixtures for the
> merge/flag logic plus live idempotency on the real GitHub source. The live sources
> are now **GitHub** (bounty/help-wanted issues) and **Kaggle** (ML competitions);
> any third drops onto the same funnel with no engine change. See
> [`ARCHITECTURE.md`](ARCHITECTURE.md#identity--deduplication-8).

## Quick start

```bash
# 1. Create a virtual environment and install deps
python -m venv .venv
source .venv/Scripts/activate        # Windows (Git Bash);  use .venv/bin/activate on macOS/Linux
pip install -r requirements.txt

# 2. Configure — copy the template and (optionally) add your GitHub token
cp .env.example .env

# 2. Configure — copy the template. Optionally add a GitHub token and (recommended)
#    a free Groq key (GROQ_API_KEY) to unlock AI analysis.
cp .env.example .env

# 3. Run a scrape, then look at what landed
python -m app.cli scrape
python -m app.cli show

# 4. (with a Groq key) Analyze the best candidates, then see the recommendations
python -m app.cli analyze --limit 5
python -m app.cli recommend

# 5. Browse, filter, triage, and open any opportunity in the web UI
python -m app.cli serve          # then open http://127.0.0.1:8000
```

A GitHub token is **optional** (the search API works unauthenticated at 10 req/min).
Add one to `.env` to get 30 req/min once you're re-running often. An **LLM key is optional
for ingestion** but is what powers the build specs and scores — get a free one at
[console.groq.com/keys](https://console.groq.com/keys). See [`REMAINING.md`](REMAINING.md)
for all keys and setup.

### Running the tests

```bash
python -m pip install pytest          # test-only dependency
python -m pytest                      # 62 tests: identity, §8 dedup, §11 currency, §9 category, Kaggle source, §12/§13 triage+lifecycle, Phase 8–11 analysis/scoring/recommend/radar
```

The suite is fully offline — it builds in-memory SQLite databases and never touches
`data/projects.db` or the network, so it's safe and fast to run on every change.

## Commands

| Command | What it does |
|---|---|
| `python -m app.cli scrape` | Fetch from all enabled sources, dedupe, and store |
| `python -m app.cli scrape --sources github` | Fetch from a specific source only |
| `python -m app.cli scrape --sources kaggle` | Fetch ML competitions from Kaggle (needs `KAGGLE_*` in `.env`) |
| `python -m app.cli show [--limit N]` | Print the most recent N items (default 20) |
| `python -m app.cli analyze [--limit N] [--force]` | AI pass (Phase 8): build spec + effort + sub-ratings on the best unanalyzed items, then auto-scores. Needs an LLM key; self-disables without one |
| `python -m app.cli rescore` | Recompute `opportunity_score` from stored ratings (Phase 9) — no LLM, safe to re-run after tweaking `app/scoring.py` |
| `python -m app.cli recommend [--per-bucket N]` | Print ranked "what to build next" buckets (Phase 10) |
| `python -m app.cli serve [--port N]` | Launch the local web UI at http://127.0.0.1:8000 |

`scrape` reports the dedup outcome of every fetched item:
`inserted` (new listing) · `merged` (another source for a listing you already have)
· `updated` (same source, re-scraped) · `flagged` (new item that looks like a
possible duplicate — kept, not merged) · `closed` (listings unseen past the grace
window, flipped to closed — §13). In `show`, a `×N` badge means N sources
reported one listing and `⚠ dup→#M` marks a flagged near-duplicate.

### The web UI (`serve`)

`python -m app.cli serve` opens a single-page **Market Radar** over the same database, with
two views:

- **Radar** — the ranked opportunity table.
  - **Market Signals tabs** (All / Build Requests / Paid / For Sale / Competitions / Open
    Source / Bounties), each with a live count. This is a *market* lens, not a job board.
  - **Domain chips** (ai, ml, rag, agents, automation, n8n, cybersecurity, devops, data,
    scripts, tools) to narrow by area.
  - **Filters**: min score, max hours, difficulty, currency, personal status, show-hidden.
  - **Sort**: best score (default), highest reward, most recent, or least effort.
  - **Columns**: `Score` (0–100 value-per-effort), `Reward`, `Effort` (hours + difficulty),
    the opportunity, and inline **status** triage. Unanalyzed items still show, with a blank
    score. Done/ignored and closed listings hide by default; your triage survives re-scrapes.
- **Recommendations** — the Phase 10 buckets as cards (best quick wins, best value per hour,
  best money-makers, best showcase project, best for learning, best n8n/automation, …).

Click any row or card to open the **opportunity detail** panel: what to build, the problem and
target user, suggested stack, implementation approach, key features, the learning / showcase /
reuse / monetization ratings, the score breakdown, **price evidence** from every original
source, "also seen elsewhere" siblings, a link to the original listing, and a suggested next
action.

The database is a plain SQLite file at `data/projects.db` — open it with
[DB Browser for SQLite](https://sqlitebrowser.org/) if you'd rather click around
than use `show`.
