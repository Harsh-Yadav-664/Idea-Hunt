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


# Display name | tenant | wd number | site — verified live (2026-09-26) to return India roles.
WORKDAY_DEFAULT_SITES = (
    "NVIDIA|nvidia|5|NVIDIAExternalCareerSite,Adobe|adobe|5|external_experienced,"
    "Salesforce|salesforce|12|External_Career_Site,Intel|intel|1|External,"
    "Mastercard|mastercard|1|CorporateCareers,Target|target|5|targetcareers,PayPal|paypal|1|jobs,"
    "HP|hp|5|ExternalCareerSite,Accenture|accenture|103|AccentureCareers,Morgan Stanley|ms|5|External,"
    "Citi|citi|5|2,Barclays|barclays|3|External_Career_Site_Barclays,BlackRock|blackrock|1|BlackRock_Professional,"
    "Motorola Solutions|motorolasolutions|5|Careers,Micron|micron|1|External,Analog Devices|analogdevices|1|External,"
    "NXP|nxp|3|careers,Lowe's|lowes|5|LWS_External_CS,eBay|ebay|5|apply,Workday|workday|5|Workday,"
    "KLA|kla|1|Search,Applied Materials|amat|1|External,Warner Bros. Discovery|warnerbros|5|global,"
    "Disney|disney|5|disneycareer,State Street|statestreet|1|Global,Cadence|cadence|1|External_Careers,"
    "Ciena|ciena|5|Careers,Thomson Reuters|thomsonreuters|5|External_Career_Site,"
    "athenahealth|athenahealth|1|External,Philips|philips|3|jobs-and-careers,CrowdStrike|crowdstrike|5|crowdstrikecareers,"
    "Broadcom|broadcom|1|External_Career,Fidelity|fmr|1|FidelityCareers"
)


def _default_workday_sites() -> str:
    return WORKDAY_DEFAULT_SITES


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
    github_require_bounty: bool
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
    # pool (bounded by llm_analyze_max_ceiling so a big over-fetch can't run away). NOTE (Wave 6):
    # feed VISIBILITY is the deterministic is_noise gate; the AI's is_opportunity only drives the
    # highlight tier / sort (db.py 'radar' sort) — it no longer hides rows.
    # feed_topic_max_share caps any single topic's share of the feed so no one topic (n8n) floods it.
    scan_overfetch_factor: int
    llm_analyze_max_ceiling: int
    feed_topic_max_share: float
    # Jobs have their own caps (they are ranked by fit, not by the Ideas relevance score) and a
    # cap on how many foreign-onsite roles the default "smart" location view still shows.
    internshala_enabled: bool
    internshala_paths: list[str]
    internshala_max_per_page: int
    unstop_enabled: bool
    unstop_max_pages: int
    jobs_max_age_big_days: int
    jobs_max_age_other_days: int
    trustmrr_enabled: bool
    trustmrr_max_items: int
    trustmrr_min_monthly_usd: float
    yc_rfs_enabled: bool
    github_bounty_min_stars: int
    github_bounty_deny_repos: list[str]
    freelancer_enabled: bool
    freelancer_queries: list[str]
    freelancer_max_per_query: int
    freelancer_min_usd: float
    freelancer_max_bids: int
    opire_enabled: bool
    opire_max_pages: int
    opire_min_usd: float
    opire_min_stars: int
    superteam_enabled: bool
    superteam_max_items: int
    superteam_min_usd: float
    jobs_scan_cap: int
    jobs_max_per_source: int
    jobs_foreign_cap: int
    # Ideas focus: domains boosted in relevance, and domains demoted (comma lists of domain slugs).
    focus_domains: list[str]
    demote_domains: list[str]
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
    smartrecruiters_companies: list[str]
    workday_enabled: bool
    workday_sites: str
    workday_queries: list[str]
    workday_max_per_company: int
    amazon_enabled: bool
    amazon_queries: list[str]
    amazon_max_items: int
    google_careers_enabled: bool
    indeed_enabled: bool
    indeed_queries: list[str]
    indeed_location: str
    indeed_max_days: int
    indeed_max_items: int
    simplify_enabled: bool
    simplify_max_days: int
    simplify_max_per_list: int
    remote_boards_enabled: bool
    jobicy_tags: list[str]
    remote_board_max_items: int
    jobs_max_age_days: int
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
                "HN_QUERIES", "ai agent,llm,rag,automation,web scraper,n8n,MRR,revenue,sold my,acquired"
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
                "cal,tscircuit,projectdiscovery,highlight,triggerdotdev,coollabsio,seveibar,documenso,traceloop",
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
            github_require_bounty=_get_bool("GITHUB_REQUIRE_BOUNTY", True),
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
            internshala_enabled=_get_bool("INTERNSHALA_ENABLED", True),
            internshala_paths=_get_list(
                "INTERNSHALA_PATHS",
                "fresher-jobs/computer-science-jobs,fresher-jobs/software-development-jobs,"
                "fresher-jobs/machine-learning-jobs,fresher-jobs/data-science-jobs,"
                "fresher-jobs/artificial-intelligence-jobs,fresher-jobs/python-django-jobs,"
                "internships/computer-science-internship/ppo-true,internships/machine-learning-internship/ppo-true,"
                "internships/computer-science-internship,internships/machine-learning-internship,"
                "internships/software-development-internship,internships/artificial-intelligence-ai-internship"),
            internshala_max_per_page=_get_int("INTERNSHALA_MAX_PER_PAGE", 25),
            unstop_enabled=_get_bool("UNSTOP_ENABLED", True),
            unstop_max_pages=_get_int("UNSTOP_MAX_PAGES", 4),
            jobs_max_age_big_days=_get_int("JOBS_MAX_AGE_BIG_DAYS", 45),
            jobs_max_age_other_days=_get_int("JOBS_MAX_AGE_OTHER_DAYS", 21),
            trustmrr_enabled=_get_bool("TRUSTMRR_ENABLED", True),
            trustmrr_max_items=_get_int("TRUSTMRR_MAX_ITEMS", 20),
            trustmrr_min_monthly_usd=_get_float("TRUSTMRR_MIN_MONTHLY_USD", 300.0),
            yc_rfs_enabled=_get_bool("YC_RFS_ENABLED", True),
            github_bounty_min_stars=_get_int("GITHUB_BOUNTY_MIN_STARS", 100),
            github_bounty_deny_repos=_get_list("GITHUB_BOUNTY_DENY_REPOS", "securebananalabs/bug-bounty"),
            freelancer_enabled=_get_bool("FREELANCER_ENABLED", True),
            freelancer_queries=_get_list(
                "FREELANCER_QUERIES",
                "website design,landing page,wordpress,shopify,web scraping,python automation,n8n,"
                "ai agent,chatbot,machine learning,data analysis,react website"),
            freelancer_max_per_query=_get_int("FREELANCER_MAX_PER_QUERY", 8),
            freelancer_min_usd=_get_float("FREELANCER_MIN_USD", 40.0),
            freelancer_max_bids=_get_int("FREELANCER_MAX_BIDS", 40),
            opire_enabled=_get_bool("OPIRE_ENABLED", True),
            opire_max_pages=_get_int("OPIRE_MAX_PAGES", 3),
            opire_min_usd=_get_float("OPIRE_MIN_USD", 20.0),
            opire_min_stars=_get_int("OPIRE_MIN_STARS", 50),
            superteam_enabled=_get_bool("SUPERTEAM_ENABLED", True),
            superteam_max_items=_get_int("SUPERTEAM_MAX_ITEMS", 15),
            superteam_min_usd=_get_float("SUPERTEAM_MIN_USD", 50.0),
            jobs_scan_cap=_get_int("JOBS_SCAN_CAP", 300),
            jobs_max_per_source=_get_int("JOBS_MAX_PER_SOURCE", 30),
            jobs_foreign_cap=_get_int("JOBS_FOREIGN_CAP", 8),
            focus_domains=_get_list("FOCUS_DOMAINS", "ai,ml,agents,rag,automation,n8n,data,scripts,web"),
            demote_domains=_get_list("DEMOTE_DOMAINS", "cybersecurity"),
            # Wave 7 keyless job APIs
            remoteok_max_items=_get_int("REMOTEOK_MAX_ITEMS", 30),
            arbeitnow_max_pages=_get_int("ARBEITNOW_MAX_PAGES", 2),
            arbeitnow_max_items=_get_int("ARBEITNOW_MAX_ITEMS", 40),
            themuse_categories=_get_list("THEMUSE_CATEGORIES", "Software Engineering,Data Science"),
            themuse_max_pages=_get_int("THEMUSE_MAX_PAGES", 3),
            themuse_max_items=_get_int("THEMUSE_MAX_ITEMS", 30),
            himalayas_max_items=_get_int("HIMALAYAS_MAX_ITEMS", 30),
            # Wave 7 ATS boards
            greenhouse_boards=_get_list("GREENHOUSE_BOARDS", "groww,druva,turing,rubrik,databricks,stripe,gitlab,mongodb,harnessinc,coinbase,okta,datadog,elastic,twilio,samsara,inmobi,razorpaysoftwareprivatelimited,fivetran,hackerrank,sigmoid,anthropic,airbnb,mixpanel"),
            lever_boards=_get_list("LEVER_BOARDS", "mindtickle,fampay,zeta,cred,meesho,paytm"),
            ashby_boards=_get_list("ASHBY_BOARDS", "sarvam,atlan,confluent,notion,openai"),
            ats_max_per_board=_get_int("ATS_MAX_PER_BOARD", 12),
            smartrecruiters_companies=_get_list("SMARTRECRUITERS_COMPANIES", "BoschGroup,swiggy,freshworks,wise,canva,grab,unacademy,mindtickle,hackerrank"),
            workday_enabled=_get_bool("WORKDAY_ENABLED", True),
            workday_sites=_get("WORKDAY_SITES") or _default_workday_sites(),
            workday_queries=_get_list("WORKDAY_QUERIES", "intern,graduate,associate,software engineer,analyst"),
            workday_max_per_company=_get_int("WORKDAY_MAX_PER_COMPANY", 5),
            amazon_enabled=_get_bool("AMAZON_ENABLED", True),
            amazon_queries=_get_list("AMAZON_QUERIES", "software development engineer,intern,graduate,data engineer,machine learning"),
            amazon_max_items=_get_int("AMAZON_MAX_ITEMS", 20),
            google_careers_enabled=_get_bool("GOOGLE_CAREERS_ENABLED", True),
            indeed_enabled=_get_bool("INDEED_ENABLED", True),
            indeed_queries=_get_list("INDEED_QUERIES", "software engineer fresher,python developer fresher,data analyst fresher,machine learning engineer,software engineer intern,graduate engineer trainee"),
            indeed_location=_get("INDEED_LOCATION", "India"),
            indeed_max_days=_get_int("INDEED_MAX_DAYS", 14),
            indeed_max_items=_get_int("INDEED_MAX_ITEMS", 40),
            simplify_enabled=_get_bool("SIMPLIFY_ENABLED", True),
            simplify_max_days=_get_int("SIMPLIFY_MAX_DAYS", 21),
            simplify_max_per_list=_get_int("SIMPLIFY_MAX_PER_LIST", 20),
            remote_boards_enabled=_get_bool("REMOTE_BOARDS_ENABLED", True),
            jobicy_tags=_get_list("JOBICY_TAGS", "python,javascript,react,machine learning,data"),
            remote_board_max_items=_get_int("REMOTE_BOARD_MAX_ITEMS", 12),
            jobs_max_age_days=_get_int("JOBS_MAX_AGE_DAYS", 45),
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
