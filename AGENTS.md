# AGENTS.md — shared context for any coding agent (Claude, Codex, Gemini, Antigravity, …)

Read this first, then `BACKLOG.md` (prioritized work + what needs the human). Source code is the
ground truth: `README.md` / `ARCHITECTURE.md` describe the Aug-18 MVP and are stale about Waves 4–8
(sections, Jobs Radar, dual-LLM, `is_noise`, over-fetch, idea kinds, job priority). Trust `app/` over them.

## Hard rules from the owner
- **Free only.** No paid APIs, no paid quota. LLMs are free-tier Groq + NVIDIA (dual-LLM round-robin/failover
  is automatic when both keys are set). Prefer deterministic code over LLM calls; spend LLM tokens only
  on the best candidates. Adding free tools/keys/sources is welcome — say what the owner must do manually.
- **Don't burn quota testing.** Tests are fully offline (`python -m pytest -q`). Don't run live scans or LLM
  calls to "check" things; tell the owner which command to run instead. A single targeted page fetch to
  build a parser is fine.
- Quality over volume: ~10–20 real, live, high-signal items per scan, no dead links, no junk.
- Keep `BACKLOG.md` current: finished → move to Done; discovered problems → add with evidence so the next
  agent doesn't start from scratch.

## What this tool is (owner's intent — do not drift)
**Ideas section = the MAIN feature.** A one-stop place to find *what to build*, so the owner stops asking
LLMs for generic ideas. Focus is **AI/ML** (also automation/n8n/scripts/data; cybersecurity is NOT their
field — demote it). It surfaces real market demand and turns it into buildable projects, with two money notions:
- **Reward (green, earnable)** — someone will pay for it: bounties (Algora, GitHub bounty issues), Devpost/Kaggle
  prizes, freelance gigs ("build me an agentic system, $X"; Upwork/Reddit/HN seeking-freelancer threads).
- **Valuation (grey, reference only)** — evidence of value: "my tool earns $X MRR", "sold for $Y", salary/budget
  figures. Never treated as earnable. (The LLM classifies earnable vs valuation vs potential in `analyze.py`.)
It should also save the owner manually hunting gigs on Upwork/Remotely/Mercor-type sites — headless
browsing via the Obscura bridge (`app/headless.py`) is how we get past API/bot limits. Filters (domain chips:
n8n / scripts / automation / agents…, signals, build type) must work even when the free-tier LLM can't
summarize, so deterministic classification matters. Filters that alter scraping parameters are wanted.
Money is a preferred signal, NOT a hard filter (unpriced ideas still rank).

**Jobs section (secondary).** Résumé-matched jobs + internships for a **2027 graduate (7th sem)**, India-based.
Must be legit (no scam/pay-to-apply postings), fit the 2027 batch, include BOTH jobs and internships but
**prefer full-time/new-grad**, show India + remote first and only a few international roles until the owner
picks Location → International.

## Commands
```bash
python -m venv .venv && .venv/Scripts/activate && pip install -r requirements.txt   # Windows Git Bash
python -m app.cli scrape [--section ideas|competitions|jobs] [--sources a b] [--limit N] [--analyze]
python -m app.cli analyze [--limit N] [--force]      # Ideas LLM pass (spends free-tier tokens)
python -m app.cli jobmatch [--limit N] [--force]     # Jobs LLM résumé match
python -m app.cli cleanjobs [--dry-run]              # re-apply deterministic job gates to stored jobs (no LLM)
python -m app.cli cleanideas [--dry-run]             # re-apply Ideas legitimacy rules (kinds) to stored ideas (no LLM)
python -m app.cli rescore | recommend | show | serve # rescore/recommend are LLM-free
python -m pytest -q                                  # offline; one file: pytest tests/test_wave8_quality.py; one test: -k name
```
`serve` = web UI at :8000 (`.claude/launch.json` has a "web" config). No lint/typecheck tooling exists.

## Architecture in one screen
`sources/*.py` (produce `RawItem`, never touch DB) → `pipeline.py` (concurrent fetch → currency → `classify.enrich`
→ **branch by section** → caps → `dedup.ingest`) → SQLite (`data/projects.db`) → on-demand LLM layer → `api.py` +
`web/index.html` (vanilla JS). Everything fails soft and self-disables when unconfigured (no key/binary → skip).
- **Shared scan path:** `app/scan.py` (`caps()`, `scrape()`) is used by BOTH the CLI and the web Run button
  (`api._run_worker`). Over-fetch: store = display cap × `SCAN_OVERFETCH_FACTOR`; analyze ≤ `LLM_ANALYZE_MAX_CEILING`.
  Jobs use their own caps (`JOBS_SCAN_CAP`, `JOBS_MAX_PER_SOURCE`).
- **Ideas legitimacy (Wave 10, `app/ideaquality.py`):** every Ideas item must be `paid_task` (money for a concrete
  software build), `demand` (someone explicitly asks for a tool; YC RFS), or `product` (Show HN / ProductHunt /
  TrustMRR verified revenue) — else it is dropped at ingest. Stored as `items.idea_kind`; `run_reclassify` (after
  every scrape, and `cleanideas`) hides kind-less legacy rows via `is_noise=1`. UI tabs = kinds. GitHub bounties need
  an amount + a real repo (not fork, >= `GITHUB_BOUNTY_MIN_STARS`, fail CLOSED) + not a bounty farm
  (`github.drop_bounty_farms`, `GITHUB_BOUNTY_DENY_REPOS`). Default Ideas sort `radar` = self score + 8 if AI-approved.
- **Ideas branch gates (pre-store, deterministic):** `is_too_vague` → `is_seeking_work` → `idea_kind` → `is_unpaid_github`
  (`GITHUB_REQUIRE_BOUNTY`) → `is_noise` → relevance floor → optional LLM triage. `classify._relevance` nudges
  `FOCUS_DOMAINS` up / `DEMOTE_DOMAINS` down. Then `analyze.py` (one LLM call/item: vet + build spec) →
  `scoring.py` (pure; weights are hardcoded constants) → `recommend.py`.
- **Self score** (`app/selfscore.py`, columns `self_score`/`self_breakdown`): deterministic 0-100 for every open Ideas row,
  recomputed after each scrape and by `rescore`; the 'radar' sort blends 60% AI + 40% self (self only when un-analyzed).
  Direct-task sources: `freelancer`, `opire` (repo must be real: not fork, >= stars), `superteam`, `algora`.
- **Feed visibility = `is_noise` (deterministic), NOT the AI.** `is_opportunity` only drives the highlight tier and
  the `radar` sort (`db.py`). Older comments/docs saying "only AI-approved shown" are wrong (Wave 5→6 pivot).
- **Jobs priority (Wave 10, `app/jobrank.py`, read time, no LLM):** 0-100 from résumé fit (LLM match or free
  prescore, 35), freshness (20), 2027 batch fit (15), company size (curated big-co list + employer size, 12), package
  (₹ LPA / stipend, 10), full-time role (+6), competition, source trust, internship PPO (+8) / winter-6-month (+6) /
  summer-2027 (−6), experience asks (−6/−12), level-II titles (−8), LLM-verified (+5). `db.list_jobs_with_alts`
  returns dicts with `rank` + `loc_label`; params `kind` (jobs|internships|all), `sort` (best|newest|pay|company|
  match), `max_age_days` (default `JOBS_MAX_AGE_DAYS`=45; open deadlines exempt), `ppo_only`, `winter_only`,
  `min_lpa`. Job sources: official careers (`workday` ~33 MNCs, `amazon`, `google`, greenhouse/lever/ashby/
  `smartrecruiters`), India boards (`indeed` via its mobile GraphQL API, internshala incl. PPO `ppo-true` paths,
  unstop, linkedin), `simplify` new-grad/intern lists, remote boards (`jobicy`, `weworkremotely`, `workingnomads`,
  remoteok, himalayas…). Big feeds pre-select with `sources/_jobpick.pick` (drop senior/non-CS, India/remote +
  early-career + newest first) BEFORE capping; `_jobutil.with_requirements` lifts "N+ years" from the FULL text.
- **Jobs branch:** bypasses Ideas gates; drops expired, `jobfilter.job_ineligible` (senior / manager / level III+ /
  3+ yrs), `jobquality.non_tech_role` (sales/finance/HR/ops/clinical…),
  `jobquality.scam_check`, `jobquality.batch_check` (grad-year); ranks by `jobquality.ingest_rank`. `jobmatch.py`
  LLM-rates (candidates pre-sorted by free `prescore` + India-first so tokens go to the best). `db.list_jobs`
  orders eligible → India/remote → fit (match_score or prescore, +bonus for full-time) and applies the
  `location` filter (`smart` = India+remote all, foreign capped by `JOBS_FOREIGN_CAP`).
- **Sections vs category are orthogonal:** `section` ∈ ideas/competitions/jobs scopes scans+feeds; `category`
  (e.g. `paid-bounty`) is reward-driven. Jobs never go through `scoring.py`/`recommend.py`.
- **LLM layer (`app/llm/`):** `MultiProvider` = same prompt round-robin/failover across groq/nvidia/openai (auto when
  ≥2 keys). Gemini/Anthropic never auto-chain. `LLM_TRIAGE_ENABLED` is a separate cheap yes/no gate.
- Jobs feed collapses the same company+title (per India/remote/foreign bucket) into one card at READ time
  (`db.list_jobs_with_alts`); job statuses: new/interested/applied/ignored (`VALID_PERSONAL_STATUS`).
- Dedup (`dedup.py`, canonical URL + fuzzy flag) is solid — see ARCHITECTURE.md §8, still accurate.

## Gotchas
- The web server does NOT auto-reload: restart `serve` (or the preview) after backend edits before checking the UI.
- Reddit's anonymous RSS budget is small per IP (x-ratelimit-remaining hits 0 after a few scans → 429); the source
  paces 5s/sub. GitHub unauthenticated = 60 calls/h shared by the GitHub + Opire repo checks → set GITHUB_TOKEN.
- Remote roles tied to a place ("Remote - US", "Seattle") are foreign: `_jobutil.remote_region_locked`.
- **Patching regexes/backslashes through shell heredocs corrupts them** (a backslash-b became a backspace byte, a
  backslash-1 became a control byte). Use the Edit/Write tools for any file containing regexes or backslashes.
- `.env` has real keys — never print/commit it. `.env.example` prose can lie about defaults: read the `=value`.
- Tests stub `pipeline.settings` with `SimpleNamespace`; adding a `settings.x` used in `pipeline.py` means
  updating those stubs (`tests/test_wave4.py`, `tests/test_wave7_jobs.py`).
- Windows console is cp1252: use `PYTHONIOENCODING=utf-8` when printing scraped titles.
- India-city regex is duplicated: `sources/_jobutil.py` `_INDIA_RE` and `web/index.html` `INDIA_RE` — keep in sync.
- LinkedIn/Naukri/Wellfound/Cutshort/Indeed/Upwork scrapers rely on brittle HTML parsing; they fail silently to zero.
- Waves 5/6 have no dedicated test files (their tests live in `test_wave4.py`); later waves: `test_wave8_*.py`,
  `test_wave9_ideas.py`, `test_wave10.py`.
