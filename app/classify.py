"""Deterministic opportunity classification — the cheap first pass (re-scope Phase 1).

Runs in the pipeline seam (like currency enrichment), never inside a source, so every
source is tagged uniformly and sources stay dumb (ARCHITECTURE.md). Pure stdlib, no
LLM: this is the cheap deterministic filter the scope demands *before* any paid model
sees an item. It does two jobs at once:

  * tag  — attach the market signals / domains / technologies a market-radar UI filters on
  * gate — score `relevance` so the pipeline can drop domain-less, reward-less noise
           (typo issues, "good first issue", generic "I'm a dev for hire" posts).

The whole point of the re-scope: optimise for *quality of opportunities*, not the number
of scraped rows. A listing with no technical domain, no technology and no reward scores 0
and never lands.
"""

from __future__ import annotations

import re

from .models import RawItem

# ── Domains (scope §4) ────────────────────────────────────────────────────────────────
# domain slug → words that imply it. Matched with word boundaries so short slugs
# ("ai", "ml", "rag", "cv") don't fire inside unrelated words ("email", "html", "cover").
_DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ai": ("ai", "artificial intelligence", "llm", "gpt", "chatbot", "genai",
           "generative ai", "openai", "claude", "gemini", "assistant"),
    "ml": ("ml", "machine learning", "deep learning", "classifier", "prediction",
           "neural network", "nlp", "computer vision", "cv", "fine-tune", "fine tuning"),
    "rag": ("rag", "retrieval augmented", "vector search", "embeddings", "semantic search",
            "knowledge base", "document q&a", "document intelligence"),
    "agents": ("agent", "agents", "agentic", "multi-agent", "autonomous", "mcp"),
    "automation": ("automation", "automate", "workflow", "integration", "pipeline",
                   "scraping", "scraper", "web scraping", "etl", "zapier", "make.com"),
    "n8n": ("n8n",),
    "web": ("website", "web design", "landing page", "web app", "wordpress", "shopify", "webflow",
            "frontend", "front-end", "next.js", "nextjs", "e-commerce", "ecommerce", "portfolio site"),
    "cybersecurity": ("security", "cybersecurity", "vapt", "pentest", "penetration testing",
                      "vulnerability", "soc", "threat", "malware", "devsecops", "osint",
                      "recon", "reconnaissance", "compliance", "tprm", "siem"),
    "devops": ("devops", "docker", "kubernetes", "ci/cd", "terraform", "ansible",
               "deployment", "infrastructure"),
    "data": ("data pipeline", "data engineering", "database", "analytics", "dashboard",
             "reporting", "dataset", "scrape data"),
    "scripts": ("script", "scripts", "cli tool", "command line", "cron", "batch job"),
    "tools": ("saas", "developer tool", "api", "extension", "plugin", "bot", "micro-saas"),
}

# ── Technologies (scope §10) ─────────────────────────────────────────────────────────
_TECH_KEYWORDS: dict[str, tuple[str, ...]] = {
    "n8n": ("n8n",),
    "python": ("python", "fastapi", "django", "flask", "pandas"),
    "typescript": ("typescript", "node.js", "nodejs", "next.js", "react"),
    "langchain": ("langchain", "llamaindex", "langgraph", "crewai", "autogen"),
    "llm": ("llm", "gpt", "openai", "claude", "gemini", "groq", "ollama", "mistral", "llama"),
    "vector-db": ("pinecone", "chroma", "weaviate", "qdrant", "faiss", "pgvector"),
    "browser-automation": ("selenium", "playwright", "puppeteer", "browser automation"),
    "docker": ("docker", "kubernetes", "container"),
    "zapier": ("zapier", "make.com", "integromat"),
    "api": ("rest api", "graphql", "webhook", "api integration"),
}

# ── Market signals (scope §6) — a source's base plus what the text/reward reveals ─────
# Base signal implied purely by which source produced the item (its default_category).
_BASE_SIGNAL: dict[str, str] = {
    "opensource": "open_source",
    "competition": "competition",
    "company-job": "company_requirement",
    "freelance-gig": "build_request",
    "freelance": "build_request",
    "showcase": "service_for_sale",   # ProductHunt-style launches: market evidence, never earnable
}

# Text patterns that reveal a market signal regardless of source (raw regex, IGNORECASE).
_SIGNAL_PATTERNS: dict[str, tuple[str, ...]] = {
    "build_request": (r"\blooking for (someone|a dev|a developer|help)", r"\bneed (someone|a dev|help)\b",
                      r"\bwant(ed)? to build\b", r"\bwho can build\b", r"\bhiring\b", r"\[hiring\]",
                      r"\bwilling to pay\b", r"\bbudget\b", r"\bbuild me\b", r"\bseeking\b", r"\[task\]"),
    "service_for_sale": (r"\bfor sale\b", r"\bselling\b", r"\bi will build\b", r"\bi can build\b",
                         r"\boffering\b", r"\[for hire\]", r"\btemplate\b", r"\bready-made\b",
                         r"\bpre-built\b", r"\bi built\b", r"\bi made\b", r"\bi've built\b",
                         r"\bi've made\b", r"\blaunch(ed|ing)?\b"),
    "company_requirement": (r"\bwe are looking\b", r"\bour (company|team|startup)\b",
                            r"\bwe need\b", r"\bjob description\b", r"\bwe're building\b"),
}

_MARKET_SIGNALS = frozenset(
    {"build_request", "service_for_sale", "company_requirement", "competition", "paid_bounty"}
)


def _compile(mapping: dict[str, tuple[str, ...]], *, boundary: bool) -> dict[str, re.Pattern]:
    out: dict[str, re.Pattern] = {}
    for key, words in mapping.items():
        if boundary:
            pat = "|".join(rf"\b{re.escape(w)}\b" for w in words)
        else:
            pat = "|".join(words)  # already regex
        out[key] = re.compile(pat, re.IGNORECASE)
    return out


_DOMAIN_RES = _compile(_DOMAIN_KEYWORDS, boundary=True)
_TECH_RES = _compile(_TECH_KEYWORDS, boundary=True)
_SIGNAL_RES = _compile(_SIGNAL_PATTERNS, boundary=False)


def _hits(low: str, res: dict[str, re.Pattern]) -> list[str]:
    return sorted(k for k, rx in res.items() if rx.search(low))


def _signals(item: RawItem, low: str) -> list[str]:
    sig: set[str] = set()
    base = _BASE_SIGNAL.get(item.default_category)
    if base:
        sig.add(base)
    if item.reward_amount is not None:
        sig.add("paid")
    for name, rx in _SIGNAL_RES.items():
        if rx.search(low):
            sig.add(name)
    if "open_source" in sig and "paid" in sig:
        sig.add("paid_bounty")
    return sorted(sig)


def _relevance(domains: list[str], techs: list[str], signals: list[str],
               reward: float | None, valuation: float | None = None) -> int:
    """Deterministic signal strength. Domains/technologies are the "is this a real technical
    project?" mass; explicit demand/bounty signals and money evidence amplify it strongly.

    build_request / paid_bounty / competition add +4 (signal_boost) and money evidence adds +3
    (reward_boost), so a short post with "SEEKING FREELANCER + $500 + n8n" reliably outranks a
    longer post that merely mentions several tech keywords. An item with no technical footprint
    survives only if it's an explicit paid build/competition ask — otherwise it scores 0.

    Wave 3: free-text amounts now land in `valuation` (grey), not `reward`. For *gating* we treat
    either as "money is on the table" so those gigs rank exactly as they did when the same amount
    was a reward — but scoring still reads only reward_usd, so this never inflates a score."""
    market = any(s in _MARKET_SIGNALS for s in signals)
    money = reward if reward is not None else valuation
    base = 2 * len(domains) + len(techs)
    if base == 0:
        return 3 if (money is not None and market) else 0
    # Explicit demand/bounty/competition signals get a strong boost so paid project requests and
    # real competitions rise above keyword-match comments that happen to mention many domain words.
    signal_boost = 4 if any(s in signals for s in ("build_request", "paid_bounty", "competition")) else 0
    reward_boost = 3 if money is not None else 0
    total = base + signal_boost + reward_boost
    # User focus (AI/ML/automation first; cybersecurity isn't their field): a small nudge only —
    # never enough to resurrect an item with no technical footprint, and cyber+money still surfaces.
    from .config import settings

    if any(d in settings.focus_domains for d in domains):
        total += 2
    elif domains and all(d in settings.demote_domains for d in domains):
        total = max(0, total - 3)
    return total


# ── Vague-post filter (source-aware minimum text length) ─────────────────────────────
# Minimum combined (title + description) character count per source before an item is
# considered worth keeping. A reward always bypasses this — a short post with a real
# budget is never noise regardless of length. Kaggle is a structured API source with
# always-complete data, so it is never length-filtered.
_SOURCE_MIN_CHARS: dict[str, int] = {
    "hackernews": 80,   # HN hiring-thread comments can be very short/vague — strict gate
    "reddit": 40,       # Reddit titles alone can be short but still descriptive
    "github": 30,       # Issue titles are usually sufficient; reward/domain does the gating
    "kaggle": 0,        # Structured source — never filter by length
}


def is_too_vague(item: RawItem) -> bool:
    """Return True if the item is probably noise: too short AND carries no money evidence.

    Called by the pipeline *after* enrich() so source_name is available, but *before*
    the relevance gate so we never waste time computing relevance on clear garbage.
    Rule: if any money was parsed — an earnable reward OR a free-text valuation — ALWAYS
    return False. Even a two-word post with a real budget is a legitimate signal worth
    keeping, and Wave 3 routes free-text amounts to valuation, so both must bypass."""
    if item.reward_amount is not None or item.valuation_amount is not None:
        return False  # money evidence present → never filter on length
    # A strong market signal is itself enough evidence to keep even a terse post: an explicit
    # paid/build request or a real competition is exactly what the radar exists to surface, and
    # (Wave 3) such gigs now carry their money in valuation — often only after the AI pass — so
    # they must not be dropped on length first. Noise still can't sneak through: a signal-only
    # post with no domain/tech scores 0 at the relevance gate and is dropped there instead.
    if any(s in (item.signals or []) for s in ("build_request", "paid_bounty", "competition")):
        return False
    min_chars = _SOURCE_MIN_CHARS.get(item.source_name, 50)
    if min_chars == 0:
        return False  # source opted out (Kaggle)
    combined = " ".join(p for p in (item.title, item.description) if p)
    return len(combined.strip()) < min_chars


# ── Supply-side filter (Wave 4) — drop "for hire" ads / résumés before any token spend ──
# The radar surfaces DEMAND (things people want built), not SUPPLY (freelancers advertising
# themselves). Reddit's r/forhire carries both directions; HN filters its own "who wants to be
# hired" thread at the source, but a stray "[FOR HIRE]" / "available for freelance work" post from
# any source is pure noise here. These match self-offer phrasing ONLY, so a demand post ("[HIRING]
# need an n8n build", "seeking a freelancer") is never caught — those stay build_request signals.
_SEEKING_WORK_RE = re.compile(
    r"\[\s*for\s*hire\s*\]"
    r"|\bhire me\b"
    r"|\bavailable for (?:hire|work|freelance|projects|new projects|new clients)\b"
    r"|\bopen to work\b"
    r"|\bseeking (?:work|a job|employment|clients|new clients|opportunities)\b"
    r"|\blooking for work\b"
    r"|\bwho wants to be hired\b",
    re.IGNORECASE,
)


def is_seeking_work(item: RawItem) -> bool:
    """True if the item is supply-side self-advertising (a freelancer/jobseeker offering their
    own services), not a demand-side build request. Checked in the pipeline right after the vague
    gate so we never spend a token trying to turn a résumé into a "project". Matches title +
    description only — raw_tags can carry a source's own "forhire" subreddit label, which is a
    board name, not the post's intent."""
    text = " ".join(p for p in (item.title, item.description) if p)
    return bool(_SEEKING_WORK_RE.search(text))


# ── Deterministic noise filter (Wave 6) — "good results without analysis" ──────────────
# The AI is no longer the visibility gate (Wave 5's is_opportunity=1 filter collapsed the feed to
# 4 items); the feed now shows every stored non-noise item and the AI only HIGHLIGHTS the ones it
# approves. So the junk the LLM used to reject — repo bug reports, docs/CI chores, support
# questions, pure discussion — must be caught deterministically here instead, cheaply and reliably.
# Two tiers:
#   _NOISE_ANY_RE      applies to EVERY source: support/question/discussion framing that is never a
#                      build opportunity ("how do I…", "[D]" discussion, "[Docs]", "anyone else").
#   _NOISE_GITHUB_RE   GitHub-only: issue-tracker chores (bug reports, CI failures, refactors, typo
#                      fixes, dependency bumps) that read as an "opportunity" nowhere but a repo.
# A money/contest signal ALWAYS overrides both (never drop a paid ask — a "[Bug]" issue carrying a
# $500 bounty is a real opportunity), mirroring the money bypass in is_too_vague / is_seeking_work.
# (build_request is excluded — see _NOISE_OVERRIDE_SIGNALS.) Matches the TITLE only: descriptions are
# noisy, and a clean title is the strongest cheap signal of a post's intent.
_NOISE_ANY_RE = re.compile(
    r"\[\s*d\s*\]"                          # r/MachineLearning [D] discussion tag
    r"|\[\s*docs?\s*\]"                     # [Doc]/[Docs] documentation posts
    r"|\[\s*discussion\s*\]"
    r"|\[\s*(?:need\s+)?support\s*\]"       # [Support] / [Need support] help requests
    r"|\[\s*q(?:uestion)?\s*\]"             # [Q] / [Question]
    r"|\bhow do (?:i|you)\b"                # "how do I fix…" support questions
    r"|\bwhy (?:doesn'?t|does not|isn'?t|won'?t|can'?t)\b"  # "why doesn't X work" support
    r"|\bwhat should i (?:learn|use|do|study)\b"
    r"|\bwtf is\b"
    r"|\banyone else\b"                     # "anyone else seeing…" chatter
    r"|\bbest (?:way|tool|tools|library|libraries|framework|resource|resources)\b",  # recommendation-seeking
    re.IGNORECASE,
)
_NOISE_GITHUB_RE = re.compile(
    r"\[\s*bug\s*\]"
    r"|\[\s*quality\s*\]"
    r"|\[\s*ci\s*\]"
    r"|\bci (?:failed|failure|is failing|broken)\b"
    r"|\btraceback\b"
    r"|\bcrash(?:es|ing|ed)?\b"
    r"|\bflaky\b"
    r"|\brefactor(?:ing|ed)?\b"
    r"|\bundocumented\b"
    r"|\btypo\b"
    r"|\bbump\b"                            # dependabot "bump X from 1.0 to 1.1"
    r"|\bupdate(?:s)? dependenc(?:y|ies)\b"
    r"|\bnightly\b|\[\s*benchmark\s*\]|\[\s*tracking\s*\]|\[\s*roadmap\s*\]"
    r"|\brelease notes?\b|\bdeprecat(?:e|ed|ion)\b|\bunit tests?\b|\blint(?:ing|er)?\b"
    r"|chore\(deps\)",
    re.IGNORECASE,
)

# A signal in this set means "there's real MONEY/CONTEST demand here" — never noise, whatever the
# title looks like (a "[Bug]" issue carrying a $500 bounty is a real opportunity). `paid` is set by
# _signals whenever a reward was parsed. NOTE: `build_request` is deliberately NOT here — it's a
# soft, inferred signal that the classifier over-applies to r/MachineLearning "[D]" discussion posts
# ("WTF is a World Model? [D]", "Best ML papers… [D]"), so letting it override would re-admit exactly
# the discussion junk this filter exists to drop. A genuine paid build ask also carries `paid`, and a
# real build request with a clean (non-noisy) title matches no pattern here anyway — so money-only
# override loses no true opportunity while closing the [D]-via-build_request leak.
_NOISE_OVERRIDE_SIGNALS = ("paid_bounty", "competition", "paid")


def is_noise(title: str, signals: list[str] | None = None, source_name: str = "") -> bool:
    """True if the item is deterministic junk that should never reach the feed — the categories the
    (now advisory-only) LLM used to reject: repo bug/CI/chore issues, docs, support questions, pure
    discussion. Wave 6 makes THIS the real visibility gate, so it must be reliable and cheap.

    A MONEY/contest signal (paid / paid_bounty / competition) always wins (never drop a paid ask),
    matching the money bypass in is_too_vague/is_seeking_work. `build_request` intentionally does NOT
    override (see _NOISE_OVERRIDE_SIGNALS). `source_name` gates the GitHub-only issue-tracker patterns
    so they don't nuke a legitimately "[bug]"-titled Reddit request."""
    if any(s in (signals or []) for s in _NOISE_OVERRIDE_SIGNALS):
        return False
    text = title or ""
    if _NOISE_ANY_RE.search(text):
        return True
    if source_name == "github" and _NOISE_GITHUB_RE.search(text):
        return True
    return False


def is_unpaid_github(item: RawItem) -> bool:
    """A GitHub issue with no bounty/money anywhere: an open-source contribution chore, not a
    market opportunity (real paid bounties come via Algora + issues carrying a $ amount/bounty label).
    Applied only when GITHUB_REQUIRE_BOUNTY is on."""
    if item.source_name != "github":
        return False
    if item.reward_amount is not None or item.valuation_amount is not None:
        return False
    tags = " ".join(item.raw_tags or []).lower()
    return "bounty" not in tags and "paid_bounty" not in (item.signals or [])


def enrich(item: RawItem) -> None:
    """Fill item.signals / domains / technologies / relevance in place (pipeline seam)."""
    text = " ".join(
        p for p in (item.title, item.description, " ".join(item.raw_tags or [])) if p
    )
    low = text.lower()
    item.domains = _hits(low, _DOMAIN_RES)
    item.technologies = _hits(low, _TECH_RES)
    item.signals = _signals(item, low)
    item.relevance = _relevance(
        item.domains, item.technologies, item.signals,
        item.reward_amount, item.valuation_amount,
    )


def relevance_of(
    *,
    domains: list[str],
    technologies: list[str],
    signals: list[str],
    reward_amount: float | None,
    valuation_amount: float | None = None,
) -> int:
    """Re-derive an item's relevance from its already-stored classification.

    Same formula `enrich` uses at ingest, exposed for the Phase 8 analyzer: it decides
    which stored items clear the (higher) `LLM_MIN_RELEVANCE_TO_ANALYZE` bar before
    spending a token, without re-running the full keyword pass over the text. Passing
    valuation keeps free-text gigs (whose money now sits in valuation) analysis-eligible."""
    return _relevance(domains, technologies, signals, reward_amount, valuation_amount)
