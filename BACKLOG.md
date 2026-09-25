# BACKLOG — prioritized, with evidence (update as you go; read AGENTS.md first)

Legend: **P1** next / highest value · **P2** soon · **P3** nice-to-have. Free-only always.

## Needs the owner (manual)
- [ ] **Add a free `GITHUB_TOKEN`** (github.com/settings/tokens → fine-grained, public repos read-only). Without it GitHub
      allows 60 calls/hour, the bounty repo checks run out, and GitHub/Opire bounties are skipped (fail closed).
- [ ] Press **Analyze** (or `python -m app.cli jobmatch`) to let the free Groq/NVIDIA LLM rate jobs against your résumé —
      it confirms eligibility (+5 "AI-verified") and writes the "why" / skill gaps on each card. Uses free-tier quota only.
- [ ] Keep résumé + **Preferred roles** current in the Jobs panel: preferred roles are also searched on LinkedIn/Indeed.
- [ ] Optional free keys: Adzuna app id/key (India aggregator), a Gemini key (see P1 "Gemini in the fallback chain").
- [ ] Reddit sometimes returns 429 for a while after several scans (per-IP budget) — it recovers on its own.

## Done
- [x] CLI and web UI share one scan path (`app/scan.py`); `scrape --limit N --analyze` mirrors the Run button.
- [x] Waves 8–9: jobs scam / batch gates, prescore, India-first location filter, Internshala + Unstop, read-time dedup,
      tracking statuses, Freelancer.com / Opire / Superteam, self score, `web` domain (details: git history).
- [x] **Wave 10 Ideas (2026-09-26):** legit-only kinds (`paid_task` / `demand` / `product`, `app/ideaquality.py`),
      kind tabs + badges + snippets in the UI, `cleanideas`; GitHub bounties need amount + real repo + not a farm
      (`drop_bounty_farms`, denylist `GITHUB_BOUNTY_DENY_REPOS`); Algora fixed (real issue titles; live org list);
      new sources **TrustMRR** (verified revenue / asking price) and **YC Requests for Startups**; Reddit switched to
      gig / revenue subs (forhire, slavelabour, DoneDirtCheap, n8n, SaaS, microsaas, SideProject) and paced 5s/sub;
      self score values real revenue evidence; default sort = self score + AI-approval boost.
- [x] **Wave 10 Jobs (2026-09-26):** deterministic priority (`app/jobrank.py`) + Jobs / Internships tabs, PPO and
      winter/6-month toggles, sorts (best / newest / pay / company / match), posted-within, min LPA, company size,
      rich cards (priority tooltip, package, posted age, 2027 fit, PPO, winter, applicants, source); non-CS role drop,
      manager / level-III+ drop, full-text "N+ years" extraction, US-only-remote detection; ~12 new sources
      (Workday ×33 MNCs, Amazon, Google, SmartRecruiters, Indeed API, SimplifyJobs, Jobicy, WeWorkRemotely,
      Working Nomads, Internshala PPO paths), expanded Greenhouse/Lever/Ashby lists; jobs store cap 300.
      Live scan: 1,008 fetched → 300 stored; feed opens on Mastercard / Amazon / Intel / Bosch India roles.
- [x] Claude adapter (`app/llm/anthropic.py`) updated to the current API (claude-opus-5, no temperature, effort low,
      refusal fallbacks) — paid, so only used if the owner sets LLM_PROVIDER=anthropic; never auto-chained.

## Probed and rejected / deferred (with evidence — don't re-probe blindly)
- Naukri JSON API → 406 "recaptcha required"; the Obscura Naukri/Cutshort scrapers returned 0 (2026-09-26).
- Foundit middleware → 400 "content negotiation failed"; Hirist API 404; Microsoft careers → TLS hostname mismatch / 429.
- JobSpy (open source) pins numpy 1.26.3 (no Python 3.13 wheel) → not installed; its Indeed method is reimplemented
  directly in `sources/indeed_api.py`.
- Workday tenants returning 422 (wrong site id): walmart, dell, qualcomm (find the right `site` from their careers URL).
- Upwork via Obscura returned 0 (Cloudflare); Polar.sh API 404; Workana/Guru 403; Zindi empty; Replit Bounties JS-only.
- r/SomebodyMakeThis is mostly whimsical wishes (not market demand) — not added.
- GitHub bounty-label search is dominated by farms / forks / zero-amount issues; Opire likewise (only a few real ones).
- SimplifyJobs lists are ~95% US roles (only ~1 India posting) — kept for the International view only.
- Unstop's API can't filter by field (~1 tech hit per page); Working Nomads yields ~2 relevant roles per scan.

## P1 — Ideas (the main feature)
1. **Web-gen as an income source (owner idea):** an "automation-friendly" tag for website briefs a template pipeline
   could fulfil (landing pages, small-business sites, Shopify/WordPress), plus Contra / PeoplePerHour sources.
2. **More demand + valuation sources:** Acquire.com / Flippa listings (valuation), IndieHackers product revenue, HN "Ask HN:
   would you pay for…" deeper search, Product Hunt with vote counts (GraphQL token).
3. **Deterministic `build_type`** so n8n / script / agent / web-app filters work when the free LLM is rate-limited.
4. **User-controlled scrape filters** in the UI (keywords, min reward, domains) that override source queries for one run.
5. **Source-yield report** (`python -m app.cli stats`): per source fetched → kept → stored → approved.
6. **Gemini / OpenRouter in the `MultiProvider` fallback chain** (`llm/base.py` `_FALLBACK_PROVIDERS`).
7. Bound analyze retries (a positive verdict with no spec is retried every run forever).

## P1 — Jobs
1. **Detail fetch for top unrated jobs** (Internshala / LinkedIn / Unstop cards have no full description → PPO,
   stipend and experience lines are missed). Fetch detail pages for the top ~30 only.
2. **Applicant counts** (LinkedIn detail pages show "N applicants"; Unstop `registerCount`) → competition part.
3. **More Workday / Greenhouse / Lever / Ashby / SmartRecruiters companies** — verify each slug with one request
   (`scratchpad/probe_boards.py` pattern) and keep only ones with India/remote roles.
4. **Company careers pages for Indian IT majors** (TCS, Infosys, Wipro, HCL mass-hiring drives) — probe for JSON APIs.
5. Write-time dedup (twins are only collapsed at read time; both still get LLM-rated).
6. `jobmatch` persona is still partly prompt text — derive fully from the `profile` row.

## P2
- Scoring weights (`scoring.py`, `selfscore.py`, `jobrank.py`) into `.env`; dedupe `_age_days` helpers.
- Startup warning when a scraper is enabled but its dependency (Obscura / key) is missing; alert on 0-yield twice.
- Refresh `README.md` / `ARCHITECTURE.md` for Waves 4–10.

## P3
- Duplicate India regex (Python + JS) → serve from one place. Saved-project workflow, NL query.
