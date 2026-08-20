# What's left — setup, deferrals, and post-MVP

This is the "what still needs a human, and what we deliberately didn't build" doc. The MVP
(Phases 0–12) is code-complete: ingestion → dedup → currency → classify → **AI analysis →
ROI scoring → recommendations**, surfaced through the Market Radar UI + opportunity detail
page. Everything below is either a key you add, or scope parked on purpose.

## 1. Manual setup you may want to do

Nothing here is required to run the pipeline — every source and the LLM layer self-disable
cleanly when unconfigured. Add what you want, in `.env` (copy from `.env.example`).

| What | Why | How |
|---|---|---|
| **LLM key (Groq)** | Unlocks the whole point of the tool — the build spec, effort estimate, and score. Without it, items ingest but stay unscored. | Free key at [console.groq.com/keys](https://console.groq.com/keys) → `GROQ_API_KEY=` in `.env` → `python -m app.cli analyze`. |
| GitHub token | 10→30 req/min on the issue/bounty source. | `GITHUB_TOKEN=` (scope `public_repo`). |
| Reddit app | Enables the Reddit build-demand source (off until creds set). | Script app at [reddit.com/prefs/apps](https://www.reddit.com/prefs/apps) → `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`. |
| Kaggle token | Enables the ML-competition source. | `kaggle.json` from Kaggle → Account → `KAGGLE_USERNAME` / `KAGGLE_KEY`. |

### First real analysis run
```bash
python -m app.cli scrape            # ingest (works with zero keys)
python -m app.cli analyze --limit 5 # send the 5 best candidates to the LLM, inspect quality
python -m app.cli recommend         # ranked "what should I build next?" buckets
python -m app.cli serve             # or browse it: http://127.0.0.1:8000
```
`analyze` is token-frugal by design: only open, unanalyzed items above
`LLM_MIN_RELEVANCE_TO_ANALYZE` are sent, best-first, capped at `LLM_MAX_ANALYZE_PER_RUN`.
It commits per item and auto-runs scoring, so a partial run is never wasted. Re-run scoring
alone (free, no LLM) with `python -m app.cli rescore` after tweaking weights in `app/scoring.py`.

### Worth flipping on now
`HN_INCLUDE_JOB_POSTS` has been `false` because a "Who is hiring?" post is an employment
listing, not a build spec. **Phase 8 changes that** — the analyzer is explicitly prompted to
extract the underlying *build requirement* from a hiring post and discard the salary/role
framing. With an LLM key set, you can set `HN_INCLUDE_JOB_POSTS=true` to mine that vein.
(Salaries are still never treated as a reward — that rule is enforced in the prompt.)

## 2. Deliberately deferred (post-MVP, not started)

Per the agreed scope, the MVP stops at Phase 12 so you can evaluate real opportunities before
more is built. These are parked, not forgotten:

- **Phase 13 — Saved-project workflow.** Deeper tracking of ones you commit to building.
- **Phase 14 — More sources.** ProductHunt, IndieHackers, more subreddits, etc. Each drops
  onto the existing pipeline seam with no engine change.
- **Phase 15 — Natural-language query.** "show me short paid n8n jobs" → filter set.
- **Full cross-source demand clustering.** Today, corroboration = existing `source_count` +
  the fuzzy `possible_duplicate_of` link, used only as *light supporting evidence* (scope
  adjustment #5) — never as the demand score itself (demand is the LLM's judgment). A real
  semantic "N independent people asked for this same thing" engine is a bigger build, deferred.
- **Source-quality follow-ups (Phases 4/5 polish).** Higher-signal GitHub gating; refining
  signal/category semantics to grow build-demand yield.

## 3. Dropped by decision — not coming back

- **Phase 16 — Portfolio management/planning.** This tool surfaces *what the market wants
  built*; it is **not** a portfolio auditor or project planner. Portfolio value survives only
  as one scoring factor (the `portfolio` sub-rating feeding the "Best showcase project" bucket)
  and nothing more.

## 4. Scope reminders baked into the MVP

- Money is an **optional ranking signal, never a hard filter** — unpriced opportunities are
  ranked, not excluded.
- The UI's market lens is **"Market Signals"** (Build Requests / Paid / For Sale / Competitions
  / Open Source / Bounties), deliberately *not* a job board.
- Recommendation buckets include **"Best showcase project"** and **"Best value per hour"**.
