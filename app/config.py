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
        )


settings = Settings.load()
