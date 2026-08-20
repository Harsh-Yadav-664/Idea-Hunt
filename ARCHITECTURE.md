# Architecture

This documents *how the code is shaped* and *why*, so each build-plan phase drops
into a seam instead of forcing a rewrite. The **what** and the **order** live in
[`build-plan.md`](build-plan.md); the **spec** lives in the PRD.

## Guiding idea: one pipeline, pluggable stages

Everything is a linear pipeline over a single normalized record type (`RawItem`).
Sources are interchangeable producers; the stages between "fetch" and "store" are
where each phase's logic lives.

```
                 ┌─────────── per source ───────────┐
  sources/*.py → │ fetch() → RawItem                 │
                 └───────────────────┬───────────────┘
                                     │
        ┌────────────────────────────┼──────────────────────────────┐
        │  pipeline.py orchestrates the ingest stages, in order:     │
        │                                                            │
        │  currency (§11) → classify (§4/§6) → dedup (§8) → store     │
        │  Phase 3          rank + cap         Phase 2      (+cat §9)  │
        └────────────────────────────────────────────────────────────┘
                                     │
                              db.py (SQLite)
                                     │
        ┌────────────────────────────┼──────────────────────────────┐
        │  on-demand intelligence layer (no LLM required to ingest): │
        │                                                            │
        │   analyze (§15) ─→ scoring (§9) ─→ recommend (§10)         │
        │   Phase 8          Phase 9          Phase 10                │
        │   (LLM, fail-soft) (pure, no LLM)   (pure buckets)         │
        └────────────────────────────────────────────────────────────┘
                                     │
                    cli.py  /  api.py + web/ (Market Radar + detail)
```

As of the MVP the ingest pipeline is `fetch → currency (§11) → classify (tag + relevance
gate) → rank/cap → dedup (§8) → store`, followed by a post-run listing-lifecycle sweep (§13).
Currency pricing runs *before* dedup, so a merge that adopts an incoming reward adopts its
priced `reward_usd` / `reward_inr` too. Classification tags each item with market signals,
domains, and technologies and applies a relevance gate + per-source/per-scan caps (the
~10–20-quality-items-per-scan constraint). The category override (§9) is resolved inside the
store step, because rule 3 — a later reward upgrading an item to `paid-bounty` — must key off
the same merge decision that owns the stored reward.

A second, **on-demand** layer turns stored listings into decisions and never runs during a
scrape: `analyze` (Phase 8) sends the best unanalyzed candidates to a configured LLM and writes
back a build spec + sub-ratings; `scoring` (Phase 9) folds those ratings and the hard signals
into a value-per-effort `opportunity_score`; `recommend` (Phase 10) slices the scored set into
ranked buckets. This layer is **fail-soft and self-disabling** — no LLM key means `analyze`
no-ops with a notice and ingestion is entirely unaffected. The web UI (`api.py` + `web/`) is a
pure **read/triage layer** over all of it — it never scrapes. Sources stay untouched by everything downstream.

## Module responsibilities

| Module | Responsibility | Depends on |
|---|---|---|
| `config.py` | Load `.env`, expose a frozen typed `Settings` singleton. No secret ever hardcoded. | — |
| `models.py` | `RawItem`: the single normalized shape every source emits. The pipeline's currency. | — |
| `net.py` | `RateLimitedClient`: HTTP `get_json` + `post_json` (the LLM layer POSTs through the same seam) with a fixed inter-request delay, exponential backoff on 429/5xx, and `Retry-After` / GitHub rate-limit-header awareness (PRD §10). **Every** source and LLM call goes through this. | httpx |
| `rewards.py` | `parse_reward()`: best-effort `$`/`₹`/`€`/`£` extraction from free text. Rough by design in Phase 1. | — |
| `canonical.py` | `normalize_canonical_url()` (§8 Step 1 identity) + `github_issue_url()` so a non-GitHub source can inherit GitHub's identity for the same issue. | — |
| `db.py` | Connection, schema init + data-preserving migration, and all SQL: the ingest set (`find_item_by_canonical`, `insert_item`, `merge_into_item`, `add_or_refresh_source`, `fx_rates` accessors), the triage/lifecycle set (`set_personal_status`, `close_stale_listings`), the intelligence read/write set (`items_needing_analysis`, `save_analysis`), and the Market Radar read set (`list_items` with the signal/domain/min_score/max_hours/difficulty/sort filters, `facet_counts`, and the detail-page trio `get_item` / `item_sources` / `duplicate_siblings`). Owns the `items`, `item_sources`, and `fx_rates` tables; applies the §9 category override at write time via `category.resolve_category`. | config, models, canonical, category |
| `category.py` | `resolve_category()`: the §9 reward-first override (any reward → `paid-bounty`, else the source default). Pure — imports nothing from the app, so `db` calls it without a cycle. | — |
| `currency.py` | `CurrencyConverter`: prices each reward into USD + INR (§11) from Frankfurter rates, cached in `fx_rates` **once per UTC day**. Injected HTTP client (offline-testable); never raises into the pipeline — degrades to stale cache, then to nulls. | net, config, db, models |
| `dedup.py` | §8 engine: `ingest()` routes each `RawItem` to insert / merge / update / flag; `title_similarity()` is the stdlib Jaccard used for near-duplicate flagging. | db, canonical, config |
| `classify.py` | The opportunity model: tags each item with **market signals** (build-request / paid / for-sale / competition / open-source / paid-bounty), **domains** (ai, ml, rag, agents, automation, n8n, cybersecurity, …), and **technologies**, and scores a deterministic **relevance** used by the pipeline's gate + per-source/per-scan caps (the ~10–20-quality-items constraint). Pure keyword/heuristic logic — no LLM. | config, models |
| `sources/base.py` | `Source` ABC: `name`, `default_category`, `fetch() -> Iterator[RawItem]`. | models |
| `sources/github.py` | GitHub Search API source; sets `reward_rank=1` on parsed rewards (structured sources would rank higher). | net, rewards, config |
| `sources/kaggle.py` | Kaggle competitions API source (HTTP Basic auth via `.env`); prize field → `reward_rank=2` (a dedicated field beats a title-parse). Self-skips when creds are blank. | net, rewards, config |
| `sources/hn.py` | Hacker News (Algolia API) demand source — Ask/Show HN plus the monthly whoishiring freelancer threads, mined for build *requirements* (never jobs; salaries are never rewards). No auth. | net, rewards, config |
| `sources/reddit.py` | Reddit build-demand source (app-only OAuth); pulls the `new` listing of configured subreddits. Self-skips when `REDDIT_CLIENT_ID`/`_SECRET` are blank. | net, rewards, config |
| `pipeline.py` | Orchestrates the ingest run: sources → currency enrich → `classify` (tag + relevance gate + rank/cap) → `dedup.ingest` → store (commit per item); isolates per-source failures so one bad source can't kill the run. After a clean pull, flips long-unseen listings to `closed` (§13), scoped to the sources that completed. | dedup, classify, db, currency, config, sources |
| `llm/` | Provider-agnostic LLM access, **built now so "provider-agnostic" is real**. `base.py`: the `LLMProvider` ABC (`complete_json`), `LLMError`, and a `get_provider(cfg)` factory that returns `None` when no key / provider `none` — the switch that lets ingestion never require an LLM. `openai_compat.py`: one class for Groq / NVIDIA / OpenAI (all `POST /chat/completions` + `response_format=json_object`). `gemini.py` / `anthropic.py`: adapters for their differing shapes. Every provider takes an **injected HTTP client** (default the shared `RateLimitedClient`) → fully offline-testable. | net, config |
| `analyze.py` | Phase 8, shaped like `currency.py` (lazy, **fail-soft**, never aborts). `OpportunityAnalyzer.run()` selects unanalyzed open candidates above the relevance floor, best-first, capped by `--limit` / `LLM_MAX_ANALYZE_PER_RUN`; one structured-JSON prompt per candidate extracts the *build requirement* (discarding any employment/salary framing) + sub-ratings; writes `problem` / `est_hours` / `difficulty` / `analysis_json` / `analyzed_at`; a per-item failure is logged and skipped. Auto-runs `scoring.rescore` at the end so a run lands fully ranked. | llm, db, scoring, config |
| `scoring.py` | Phase 9 — **pure, deterministic, config-weighted**, no LLM. `compute()` folds the LLM sub-ratings + hard signals (`reward_usd`, `source_count` as *supporting evidence only*, `est_hours` for effort) into an `opportunity_score` (0–100) tilted toward **value-per-effort**; a non-opportunity is kept but heavily penalized. `rescore(conn)` re-folds score + breakdown into every analyzed row — re-runnable for free after tweaking weights. | config, db |
| `recommend.py` | Phase 10 — deterministic ranked buckets over analyzed rows: best quick win (≤5h), best under-10h, **best value per hour** (score/effort — adjustment #3), best learning, **best showcase project** (needs portfolio strength — adjustment #2), best monetization, best reusable, best AI/agent, best n8n/automation, best cybersecurity. Pure filter+sort; no LLM. | db |
| `api.py` | Web backend: FastAPI over the `db` read/triage functions — `GET /api/items` (Market Radar list + facet counts + all filters/sort), `GET /api/recommendations` (Phase 10 buckets), `GET /api/items/{id}` (full row + parsed analysis + price-evidence sources + fuzzy siblings), and `POST` status triage. A fresh `db.connect()` per request; no logic of its own. | fastapi, db, recommend |
| `web/index.html` | The single-page **Market Radar** (§16): signal tabs + domain chips + score/effort/difficulty/currency/status filters + sort, a Score/Reward/Effort table with inline triage, a Recommendations view, and a slide-in opportunity detail panel. Vanilla JS + `fetch`, no build step. | — |
| `cli.py` | `scrape` / `show` / `analyze` / `rescore` / `recommend` / `serve` entrypoints; `scrape` tallies dedup outcomes, `show` renders `×N` / `⚠ dup→#M`, `analyze` runs the LLM pass (self-disables without a key), `rescore` re-folds scores with no LLM, `recommend` prints the buckets, `serve` launches the UI (uvicorn imported lazily). | pipeline, db, analyze, scoring, recommend, api |

## Data model

Phase 1 created the **full `items` table** (PRD §7). Phase 2 adds the `item_sources`
table (the provenance trail — one row per source that reported a listing, `UNIQUE`
on `(item_id, source_name, source_url)`) and one column, `reward_rank`, applied by a
**data-preserving migration** in `db._migrate()`: existing databases gain the column
and get their `canonical_url`s re-normalized in place, without dropping a row. The
`possible_duplicate_of` column shipped in Phase 1 but only starts being written in
Phase 2. **Phase 3** adds the `fx_rates` table — a per-UTC-day cache of conversion
multipliers, `PRIMARY KEY (date, currency)` — and starts writing `reward_usd` /
`reward_inr` alongside, and only ever with, the reward they price. **Phase 4** adds no
column: the §9 category is stored in the existing `category` column, decided at write
time (see below). **Phase 6** adds no column either — `personal_status` (§12) and
`listing_status` (§13), both present since Phase 1, finally get written: you set the
former from the UI (the scraper never touches it, so triage survives every re-scrape),
and the post-run sweep flips the latter to `closed`. The UI reads through
`db.list_items`, which hides done/ignored/closed by default and sorts by `reward_usd`
descending (SQLite orders NULLs last under DESC, so unpriced items sink, per §11).

The **intelligence layer (Phases 8–10)** likewise adds **no column** — it finally writes the
six that shipped dormant in the Phase 1 schema: `analyze` fills `problem`, `est_hours`,
`difficulty`, `analysis_json`, and `analyzed_at`; `scoring` fills `opportunity_score` (and folds
its breakdown into `analysis_json`). Classification writes the `signals` / `domains` /
`technologies` tag columns. This is why the whole layer was purely additive — the schema was
designed ahead for it.

## Identity & deduplication (§8)

Dedup is the phase the build plan flags as riskiest, so it lives in one module
(`dedup.py`) with a single entry point — `ingest(conn, item)` — and is proven by a
dedicated test suite. It runs in four steps:

1. **Canonical identity.** `canonical.normalize_canonical_url()` reduces a URL to a
   byte-stable identity: drop query/fragment and trailing slash, upgrade `http→https`,
   drop `www.`, and lowercase the host — plus the GitHub path — so `Acme/Widgets` and
   `acme/widgets` collide. A non-GitHub source (a bounty aggregator) can call
   `github_issue_url(owner, repo, number)` to *inherit* the same identity for an issue
   it merely re-lists.

2. **Exact-match merge.** If the canonical URL already exists, the incoming item does
   **not** create a new row. Its descriptive fields refresh the existing item and a new
   `item_sources` row records the provenance. The reward is overwritten **only** from a
   higher-`reward_rank` source (structured API field > text-parsed > none), so a precise
   bounty amount is never clobbered by a rough text parse. When a reward *is* adopted, its
   priced `reward_usd` / `reward_inr` are adopted with it (they must never drift from the
   reward they price) and the category is upgraded to `paid-bounty` (§9 rule 3) — one-way:
   a later reward-less sighting never downgrades it. `personal_status`, `first_seen_at`,
   and `canonical_url` are never touched by a merge.

3. **Fuzzy flag (never a silent merge).** With no exact match, `title_similarity()`
   (stdlib Jaccard over lowercased title tokens) is compared against every existing item
   **in the same category** — category is a hard partition. Above
   `settings.fuzzy_title_threshold` (0.85) the item is still **inserted** as its own row,
   but with `possible_duplicate_of` pointing at the closest match. A guess only flags for
   human review; it never merges.

4. **Re-ingestion is idempotent.** Re-scraping the same source updates `last_seen_at`
   and mutable fields but creates nothing new, and anything the user set
   (`personal_status`) survives untouched. `ingest()` returns which of these happened:
   `inserted` · `merged` (new source of an existing item) · `updated` (same source,
   re-scraped) · `flagged` (new item + `possible_duplicate_of` set).

**Two levels of idempotency guard the table:** `items.canonical_url` is `UNIQUE`
(one row per identity) and `item_sources` is `UNIQUE(item_id, source_name,
source_url)` (one provenance row per source per item). This was proven live against
GitHub: two back-to-back scrapes went `inserted=52, merged=7, flagged=1` then
`inserted=0, merged=0, updated=60, flagged=0` — the second run touched all 60 sources
and created zero new rows.

**Why there is no `algora.py`.** Phase 2 was specced as "Algora source + dedup", but
Algora no longer exposes a usable public bounty feed (verified live). Rather than fake
a dead source, the engine is proven **source-agnostically**: deterministic offline
fixtures exercise every merge/flag branch (including the mandated *two sources → one
item, two `item_sources` rows* case, using a real GitHub URL reached via two different
source URLs), and the live GitHub scrape proves idempotency end-to-end. Phase 5 added
**Kaggle** as the real second source — a competition with a cash prize flows through the
same funnel and the reward-first rule promotes it to `paid-bounty`. When a further source
arrives, it drops onto this seam with no engine change.

## Intelligence layer (Phases 8–10, §15)

The analysis layer is deliberately a **second, on-demand pass** rather than a stage inside the
scrape — that separation is the whole design:

- **Ingestion never spends a token.** `scrape` / `show` / `serve` run fully with zero LLM
  config. You decide when to pay for analysis (`analyze`), on how many items (`--limit` /
  `LLM_MAX_ANALYZE_PER_RUN`), and only the best unanalyzed candidates above the relevance floor
  are ever sent — §15's "cheap filter first, model only on what needs it."
- **Self-disabling, not conditionally-wired.** `get_provider()` returns `None` when no key is
  set (or provider `none`), and `analyze` treats that as a clean no-op with a notice and exit-0
  — the identical contract Reddit/Kaggle use to self-skip. Nothing downstream branches on
  "is the LLM on"; unanalyzed items simply carry a null score and still list/filter/triage.
- **Providers mirror `currency.py`'s injected-client seam.** Every provider takes an HTTP client
  (default the shared `RateLimitedClient`, so LLM calls inherit the same 429/5xx backoff). In
  tests a `FakeLLMClient` returns canned JSON, so the entire layer is exercised **offline with
  zero real calls** — the hard guardrail from the plan.
- **Analysis and scoring are split on purpose.** The LLM only emits *judgments* (a build spec +
  1–5 sub-ratings); turning those into the `opportunity_score` is `scoring.py` — **pure,
  deterministic, config-weighted**. So the formula is transparent, the value-per-effort tilt
  lives in weights you can read, and `rescore` re-ranks the whole table for free after a weight
  change, with no new LLM calls.
- **`source_count` is supporting evidence, not the demand score** (adjustment #5). Demand is the
  LLM's judgment; the count only nudges. A real "N independent people asked for this" semantic
  engine is deferred (see [`REMAINING.md`](REMAINING.md)) — today corroboration stays the
  existing `source_count` + fuzzy `possible_duplicate_of` link, used lightly.

## Conventions

- **Config over constants**: anything you'd tweak between runs (labels, delays,
  paths, later: API keys, thresholds, provider) comes from `.env` via `config.py`.
- **Sources never write to the DB**: they only *produce* `RawItem`s. Storage,
  dedup, and enrichment are the pipeline's job. This keeps sources trivial to add.
- **Fail soft per source**: `pipeline.run` catches per-source exceptions so a
  single flaky source degrades gracefully instead of aborting the whole scrape.
- **Timestamps** are UTC ISO-8601 strings (`first_seen_at`, `last_seen_at`).
