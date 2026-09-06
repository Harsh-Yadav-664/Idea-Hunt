"""Configuration — loads `.env` and exposes a single typed, frozen `settings` object.

Rule (PRD §0): secrets and anything you'd tweak between runs come from the
environment, never hardcoded. Import `settings` anywhere; it's built once at import.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Repo root = the directory that contains the `app/` package.
ROOT = Path(__file__).resolve().parent.parent

# Load `.env` from the repo root if present. `.env.example` is the template.
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _get_int(name: str, default: int) -> int:
    raw = _get(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    raw = _get(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _get_list(name: str, default: str) -> list[str]:
    raw = _get(name) or default
    return [part.strip() for part in raw.split(",") if part.strip()]


def _get_bool(name: str, default: bool) -> bool:
    raw = _get(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    github_token: str
    github_labels: list[str]
    github_max_per_label: int
    kaggle_username: str
    kaggle_key: str
    kaggle_max_pages: int
    reddit_subreddits: list[str]
    reddit_listing: str
    reddit_max_per_sub: int
    reddit_user_agent: str
    reddit_client_id: str
    reddit_client_secret: str
    hn_queries: list[str]
    hn_max_per_query: int
    hn_hiring_threads: bool
    hn_hiring_thread_count: int
    hn_max_thread_comments: int
    hn_hiring_include_supply: bool
    hn_include_job_posts: bool
    min_relevance: int
    max_items_per_source: int
    scan_item_cap: int
    database_path: Path
    request_delay_seconds: float
    fuzzy_title_threshold: float
    fx_api_url: str
    listing_grace_days: int
    web_host: str
    web_port: int
    llm_provider: str
    llm_model: str
    llm_api_key: str
    llm_max_analyze_per_run: int
    llm_min_relevance_to_analyze: int
    llm_triage_enabled: bool        # opt-in: LLM yes/no quality gate during scrape
    # Multi-provider / per-task model routing (Wave 3, §15): triage and analysis can run on
    # different providers+models, each using its own key. All keys present in the env are
    # loaded into provider_keys so get_provider_for(role) can pick the right one per task.
    llm_triage_provider: str
    llm_triage_model: str
    llm_analyze_provider: str
    llm_analyze_model: str
    provider_keys: dict[str, str]
    # Upwork RSS job feed (no auth required — public XML feed, silently skipped if quota hit)
    upwork_queries: list[str]
    upwork_max_per_query: int
    # Devpost hackathons (Wave 3): keyless JSON, real cash-prize competitions.
    devpost_max_pages: int
    # ProductHunt (Wave 3): keyless Atom feed — market-evidence / inspiration, never earnable.
    producthunt_max_items: int
    producthunt_token: str
    # Algora OSS bounties (Wave 3): no global feed — curate org slugs; best-effort HTML scrape.
    algora_orgs: list[str]
    algora_min_usd: float
    algora_max_per_org: int
    # Remotive remote jobs (Wave 3): keyless JSON, OFF by default — the future Jobs-tab seed.
    remotive_enabled: bool
    remotive_queries: list[str]
    remotive_max_per_query: int
    # GitHub quality gate (Wave 3): min stars (0 = off, avoids extra per-repo API calls).
    github_min_stars: int
    # Pipeline fairness (Wave 3): guarantee each source this many slots before the global cap.
    scan_source_floor: int
    # Wave 4 — AI-curated concurrent scan. How many analysis LLM calls run at once, and a
    # per-provider minimum spacing between calls so a concurrent run stays under a provider's
    # RPM ceiling (NVIDIA ≈ 40 rpm ⇒ 1.6s ≈ 37 rpm) instead of only reacting to 429s.
    llm_analyze_concurrency: int
    llm_min_interval_seconds: float
    # Wave 4 — Upwork via the Obscura headless bridge. OFF until the binary exists (its public
    # RSS is dead: 410/Cloudflare-403). obscura_bin overrides binary discovery in app/headless.py.
    upwork_enabled: bool
    obscura_bin: str
    # Wave 5 — over-fetch → vet-all → show-only-approved. A scan STORES up to
    # scan_overfetch_factor × the display cap (SCAN_ITEM_CAP), the analyzer vets that whole
    # pool (bounded by llm_analyze_max_ceiling so a big over-fetch can't run away), and the feed
    # shows ONLY the AI-approved items up to the display cap — fewer if fewer pass, never padded.
    # feed_topic_max_share caps any single topic's share of the feed so no one topic (n8n) floods it.
    scan_overfetch_factor: int
    llm_analyze_max_ceiling: int
    feed_topic_max_share: float
    # Wave 7 job sources — keyless APIs
    remoteok_max_items: int
    arbeitnow_max_pages: int
    arbeitnow_max_items: int
    themuse_categories: list[str]    # e.g. ["Software Engineering", "Data Science"]
    themuse_max_pages: int
    themuse_max_items: int
    himalayas_max_items: int
    # Wave 7 job sources — ATS boards (Greenhouse / Lever / Ashby)
    greenhouse_boards: list[str]
    lever_boards: list[str]
    ashby_boards: list[str]
    ats_max_per_board: int
    # Wave 7 job sources — key-gated (Adzuna India, Jooble)
    adzuna_app_id: str
    adzuna_app_key: str
    adzuna_country: str
    adzuna_queries: list[str]
    adzuna_results_per_page: int
    adzuna_max_days_old: int
    jooble_key: str
    jooble_keywords: list[str]
    jooble_location: str
    jooble_max_per_query: int
    # Wave 7 job sources — LinkedIn guest endpoint (keyless, opt-in, throttle-tolerant)
    linkedin_enabled: bool
    linkedin_queries: list[str]
    linkedin_location: str
    linkedin_max_pages: int
    linkedin_max_items: int
    # Wave 7 job sources — Obscura best-effort scrapers (Naukri/Wellfound/Cutshort/Indeed)
    job_scrapers_enabled: bool
    job_scrape_queries: list[str]
    job_scrape_max_per_query: int

    @classmethod
    def load(cls) -> "Settings":
        db_raw = _get("DATABASE_PATH", "data/projects.db")
        db_path = Path(db_raw)
        if not db_path.is_absolute():
            db_path = ROOT / db_path
        # Phase 8 LLM layer (§15): provider-agnostic, config-selected, free-first (Groq).
        # The key comes from LLM_API_KEY, or a provider-specific fallback (GROQ_API_KEY, …) —
        # never hardcoded. A blank key makes the analysis layer self-disable, exactly like the
        # Reddit/Kaggle sources do, so ingestion still runs with no AI configured.
        llm_provider = (_get("LLM_PROVIDER", "groq") or "groq").lower()
        _provider_key_env = {
            "groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY", "nvidia": "NVIDIA_API_KEY",
            "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
        }
        llm_api_key = _get("LLM_API_KEY") or _get(_provider_key_env.get(llm_provider, ""))
        if not llm_api_key and llm_provider == "gemini":
            llm_api_key = _get("GOOGLE_API_KEY")  # Google's SDKs commonly use this name
        # Multi-provider routing (§15): collect every provider key present in the env, so
        # triage and analysis can run on different providers, each with its own key. The
        # generic LLM_API_KEY is attributed to the primary LLM_PROVIDER.
        provider_keys: dict[str, str] = {}
        for _prov, _env in _provider_key_env.items():
            _val = _get(_env)
            if _val:
                provider_keys[_prov] = _val
        if "gemini" not in provider_keys:
            _g = _get("GOOGLE_API_KEY")
            if _g:
                provider_keys["gemini"] = _g
        if llm_api_key and llm_provider not in provider_keys:
            provider_keys[llm_provider] = llm_api_key
        return cls(
            github_token=_get("GITHUB_TOKEN"),
            github_labels=_get_list("GITHUB_LABELS", "bounty,help wanted"),
            github_max_per_label=_get_int("GITHUB_MAX_PER_LABEL", 30),
            # Kaggle API credentials (§5/§6): from the `kaggle.json` you download at
            # kaggle.com → Account → Create New API Token. Required to fetch competitions;
            # the source skips itself (never errors) when either is blank.
            kaggle_username=_get("KAGGLE_USERNAME"),
            kaggle_key=_get("KAGGLE_KEY"),
            kaggle_max_pages=_get_int("KAGGLE_MAX_PAGES", 1),
            # Reddit demand source (Phase 3): public .json, no auth, descriptive UA required.
            # Curated for build-request signal in AI/ML/automation/n8n/cyber, not generic gigs.
            reddit_subreddits=_get_list(
                "REDDIT_SUBREDDITS",
                "forhire,n8n,automation,AI_Agents,LocalLLaMA,SaaS,cybersecurity,MachineLearning",
            ),
            reddit_listing=_get("REDDIT_LISTING", "new") or "new",
            reddit_max_per_sub=_get_int("REDDIT_MAX_PER_SUB", 25),
            reddit_user_agent=_get(
                "REDDIT_USER_AGENT", "market-radar/0.1 (personal build-opportunity radar)"
            ),
            # App-only OAuth (client_credentials) — the reliable path; the anonymous .json
            # endpoint 403-blocks after a few calls. Free "script" app at
            # reddit.com/prefs/apps. Both blank → the Reddit source self-skips.
            reddit_client_id=_get("REDDIT_CLIENT_ID"),
            reddit_client_secret=_get("REDDIT_CLIENT_SECRET"),
            # Hacker News (Algolia API, no auth): keywords searched newest-first within
            # Ask/Show HN — the in-scope demand/supply signal. Reliable, always-live links.
            hn_queries=_get_list(
                "HN_QUERIES", "n8n,ai agent,automation,llm,rag,web scraper"
            ),
            hn_max_per_query=_get_int("HN_MAX_PER_QUERY", 15),
            # HN monthly hiring threads (whoishiring bot): "Who is hiring?", "Who wants to
            # be hired?", "Freelancer? Seeking freelancer?" — each top-level comment is a
            # real demand/supply post. The strongest keyless build-demand vein on HN.
            hn_hiring_threads=_get_bool("HN_HIRING_THREADS", True),
            hn_hiring_thread_count=_get_int("HN_HIRING_THREAD_COUNT", 3),
            hn_max_thread_comments=_get_int("HN_MAX_THREAD_COMMENTS", 40),
            # Demand vs supply: the monthly threads are "Who is hiring?" (companies →
            # demand), "Freelancer? Seeking freelancer?" (mixed), and "Who wants to be
            # hired?" (résumés → supply, the anti-goal). Default keeps demand only; flip
            # this on to also harvest the supply side (who's available to build).
            hn_hiring_include_supply=_get_bool("HN_HIRING_INCLUDE_SUPPLY", False),
            # "Who is hiring?" posts are employment listings, not build opportunities, so
            # they're OFF by default (turning one into a buildable project needs the Phase 8
            # LLM extraction layer). Flip on only once that layer can extract the underlying
            # build requirement and discard the job/salary framing.
            hn_include_job_posts=_get_bool("HN_INCLUDE_JOB_POSTS", False),
            # Quality gate + volume caps (user constraint: ~10–20 real opportunities/scan,
            # never 100+ dead rows). min_relevance drops noise; the caps keep only the
            # highest-relevance items per source and per whole scan.
            min_relevance=_get_int("MIN_RELEVANCE", 1),
            max_items_per_source=_get_int("MAX_ITEMS_PER_SOURCE", 15),
            scan_item_cap=_get_int("SCAN_ITEM_CAP", 20),
            database_path=db_path,
            request_delay_seconds=_get_float("REQUEST_DELAY_SECONDS", 1.5),
            # §8 step 3: normalized-title Jaccard at/above this → flag as possible duplicate.
            # High by default (0.85) — a fuzzy hit only *flags*, never merges, so err toward
            # fewer false links; lower it if near-identical reposts slip through unflagged.
            fuzzy_title_threshold=_get_float("FUZZY_TITLE_THRESHOLD", 0.85),
            # §11: FX provider base URL. Frankfurter is free, key-less, ECB-backed, and
            # covers USD/INR/EUR/GBP. Point at the versioned host directly — the legacy
            # api.frankfurter.app now only 301-redirects here, so depending on that redirect
            # is a needless point of failure. Swap via env to point at a mirror or self-host.
            fx_api_url=_get("FX_API_URL", "https://api.frankfurter.dev/v1").rstrip("/"),
            # §13: an item unseen this many days (across runs of the sources that own it)
            # flips listing_status open→closed, so dead listings drop out of default views.
            listing_grace_days=_get_int("LISTING_GRACE_DAYS", 7),
            # Phase 6 local web UI bind address.
            web_host=_get("WEB_HOST", "127.0.0.1"),
            web_port=_get_int("WEB_PORT", 8000),
            # Phase 8 AI analysis (§15). provider ∈ {groq,gemini,nvidia,openai,anthropic,none};
            # a blank LLM_MODEL falls back to each provider's own sensible default. The caps
            # enforce §15's "don't send every listing to a model": per run only the top-N
            # unanalyzed candidates at/above the relevance floor are ever sent to the LLM.
            llm_provider=llm_provider,
            llm_model=_get("LLM_MODEL"),
            llm_api_key=llm_api_key,
            llm_max_analyze_per_run=_get_int("LLM_MAX_ANALYZE_PER_RUN", 20),
            llm_min_relevance_to_analyze=_get_int("LLM_MIN_RELEVANCE_TO_ANALYZE", 3),
            llm_triage_enabled=_get_bool("LLM_TRIAGE_ENABLED", False),
            # Per-task routing: each role's provider/model falls back to the generic
            # LLM_PROVIDER/LLM_MODEL. Leaving a role model blank picks a role-appropriate
            # default in get_provider_for() (small model for triage, provider default for analyze).
            llm_triage_provider=(_get("LLM_TRIAGE_PROVIDER") or llm_provider).lower(),
            llm_triage_model=_get("LLM_TRIAGE_MODEL") or _get("LLM_MODEL"),
            llm_analyze_provider=(_get("LLM_ANALYZE_PROVIDER") or llm_provider).lower(),
            llm_analyze_model=_get("LLM_ANALYZE_MODEL") or _get("LLM_MODEL"),
            provider_keys=provider_keys,
            # Upwork RSS: public job-feed XML, one request per query term, no auth.
            # Silently skipped if the feed returns an error or empty result.
            upwork_queries=_get_list(
                "UPWORK_QUERIES",
                "automation,n8n workflow,ai agent,python script,web scraper,make.com,"
                "zapier automation,llm,rag pipeline,discord bot",
            ),
            upwork_max_per_query=_get_int("UPWORK_MAX_PER_QUERY", 10),
            # Devpost hackathons: keyless JSON, real cash prizes → earnable competitions.
            devpost_max_pages=_get_int("DEVPOST_MAX_PAGES", 2),
            # ProductHunt: keyless Atom feed → market evidence only (never earnable).
            producthunt_max_items=_get_int("PRODUCTHUNT_MAX_ITEMS", 25),
            producthunt_token=_get("PRODUCTHUNT_TOKEN"),
            # Algora OSS bounties: no global feed — curate org slugs (wrong slugs fail soft,
            # so no dead rows). ALGORA_MIN_USD drops the sub-$X micro-bounties.
            algora_orgs=_get_list(
                "ALGORA_ORGS",
                "calcom,documenso,tscircuit,remotion-dev,highlight,traceloop",
            ),
            algora_min_usd=_get_float("ALGORA_MIN_USD", 20.0),
            algora_max_per_org=_get_int("ALGORA_MAX_PER_ORG", 15),
            # Remotive remote jobs: OFF by default (the future Jobs-tab seed, not the radar).
            remotive_enabled=_get_bool("REMOTIVE_ENABLED", False),
            remotive_queries=_get_list(
                "REMOTIVE_QUERIES", "python,automation,ai,machine learning,data"
            ),
            remotive_max_per_query=_get_int("REMOTIVE_MAX_PER_QUERY", 10),
            # GitHub quality gate: 0 = off (no extra per-repo API calls); >0 filters low-star repos.
            github_min_stars=_get_int("GITHUB_MIN_STARS", 0),
            # Pipeline fairness: guarantee each source up to this many slots before the global cap.
            scan_source_floor=_get_int("SCAN_SOURCE_FLOOR", 3),
            # Wave 4 AI-curated scan: bounded concurrency for analysis + proactive per-provider
            # spacing (keeps a 4-wide run under NVIDIA's ~40 rpm; 0 disables the spacing).
            llm_analyze_concurrency=_get_int("LLM_ANALYZE_CONCURRENCY", 4),
            llm_min_interval_seconds=_get_float("LLM_MIN_INTERVAL_SECONDS", 1.6),
            # Wave 4 Upwork/Obscura bridge: OFF by default; the source self-skips until enabled.
            upwork_enabled=_get_bool("UPWORK_ENABLED", False),
            obscura_bin=_get("OBSCURA_BIN"),
            # Wave 5 over-fetch → vet-all → show-only-approved. Store factor × the display cap,
            # analyze the whole stored pool (capped at the ceiling so it can't run away), then the
            # is_opportunity=1 filter + display cap surface only AI-approved items. The topic-share
            # cap keeps any one topic (e.g. n8n) from dominating the feed.
            scan_overfetch_factor=max(1, _get_int("SCAN_OVERFETCH_FACTOR", 2)),
            llm_analyze_max_ceiling=_get_int("LLM_ANALYZE_MAX_CEILING", 200),
            feed_topic_max_share=_get_float("FEED_TOPIC_MAX_SHARE", 0.3),
            # Wave 7 keyless job APIs
            remoteok_max_items=_get_int("REMOTEOK_MAX_ITEMS", 30),
            arbeitnow_max_pages=_get_int("ARBEITNOW_MAX_PAGES", 2),
            arbeitnow_max_items=_get_int("ARBEITNOW_MAX_ITEMS", 40),
            themuse_categories=_get_list("THEMUSE_CATEGORIES", "Software Engineering,Data Science"),
            themuse_max_pages=_get_int("THEMUSE_MAX_PAGES", 3),
            themuse_max_items=_get_int("THEMUSE_MAX_ITEMS", 30),
            himalayas_max_items=_get_int("HIMALAYAS_MAX_ITEMS", 30),
            # Wave 7 ATS boards
            greenhouse_boards=_get_list("GREENHOUSE_BOARDS", ""),
            lever_boards=_get_list("LEVER_BOARDS", ""),
            ashby_boards=_get_list("ASHBY_BOARDS", ""),
            ats_max_per_board=_get_int("ATS_MAX_PER_BOARD", 20),
            # Wave 7 key-gated aggregators
            adzuna_app_id=_get("ADZUNA_APP_ID"),
            adzuna_app_key=_get("ADZUNA_APP_KEY"),
            adzuna_country=_get("ADZUNA_COUNTRY", "in"),
            adzuna_queries=_get_list("ADZUNA_QUERIES", "software engineer intern,data science intern,python developer"),
            adzuna_results_per_page=_get_int("ADZUNA_RESULTS_PER_PAGE", 20),
            adzuna_max_days_old=_get_int("ADZUNA_MAX_DAYS_OLD", 30),
            jooble_key=_get("JOOBLE_KEY"),
            jooble_keywords=_get_list("JOOBLE_KEYWORDS", "software engineer intern,machine learning intern,python intern"),
            jooble_location=_get("JOOBLE_LOCATION", "India"),
            jooble_max_per_query=_get_int("JOOBLE_MAX_PER_QUERY", 15),
            # Wave 7 LinkedIn guest endpoint
            linkedin_enabled=_get_bool("LINKEDIN_ENABLED", False),
            linkedin_queries=_get_list("LINKEDIN_QUERIES", "software engineer intern,SDE intern,data science intern"),
            linkedin_location=_get("LINKEDIN_LOCATION", "India"),
            linkedin_max_pages=_get_int("LINKEDIN_MAX_PAGES", 3),
            linkedin_max_items=_get_int("LINKEDIN_MAX_ITEMS", 30),
            # Wave 7 Obscura best-effort scrapers
            job_scrapers_enabled=_get_bool("JOB_SCRAPERS_ENABLED", False),
            job_scrape_queries=_get_list("JOB_SCRAPE_QUERIES", "software engineer intern,SDE intern,data science intern,python developer"),
            job_scrape_max_per_query=_get_int("JOB_SCRAPE_MAX_PER_QUERY", 10),
        )


settings = Settings.load()
