"""The normalized record that flows through the pipeline.

Every source's `fetch()` yields `RawItem`s; the pipeline enriches and stores them.
Keeping this the single shared shape is what lets sources stay dumb and
interchangeable (see ARCHITECTURE.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RawItem:
    # Identity / provenance
    source_name: str                 # e.g. "github"
    source_url: str                  # the URL as it appeared on that source
    canonical_url: str               # dedup identity (§8); == source_url for GitHub in Phase 1

    # Content
    title: str
    default_category: str            # source default per §9; reward-first override is Phase 4
    section: str = "ideas"           # top-level tab (Wave 4): ideas / competitions / jobs; set from the Source
    description: str | None = None   # raw source text, truncated (§7); None if the source gives none
    raw_tags: list[str] = field(default_factory=list)

    # Reward, as seen at the source (raw values are never overwritten by conversion)
    raw_reward_text: str | None = None   # the exact substring pay was parsed from
    reward_amount: float | None = None
    reward_currency: str | None = None   # normalized code: USD / INR / EUR / GBP
    reward_rank: int = 0                 # reliability of this reward (§8 step 2): a structured
                                         # API field outranks a value parsed from a title/label,
                                         # so on merge the better source's reward wins. 0 = none.

    # Reward priced into our two reference currencies (§11), filled by the currency
    # stage in the pipeline seam. Both stay None for non-monetary listings.
    reward_usd: float | None = None
    reward_inr: float | None = None

    # Valuation: reference/historical business figure (e.g. "sold for $50k", "ARR $10k").
    # Parsed separately by rewards.parse_valuation() — never an earnable reward, purely
    # informational market-value context stored in its own DB columns.
    valuation_amount: float | None = None
    valuation_currency: str | None = None

    # Jobs (Wave 7) — source-known facts a job posting carries that an idea/competition doesn't.
    # All None on non-job sources (they simply never set them). Persisted to their own nullable
    # `items` columns at ingest; the résumé matcher (jobmatch.py) may later refine work_mode /
    # application_deadline from the description. Salary/stipend is NOT here — it rides
    # valuation_amount/currency (a wage is never an earnable reward, per the money model).
    company: str | None = None               # hiring company / org name
    location: str | None = None              # posting location string (city / "Remote" / "India")
    work_mode: str | None = None             # remote / hybrid / onsite (as the source states it)
    application_deadline: str | None = None  # ISO date the listing closes, when the source gives one

    # Timing
    posted_date: str | None = None       # source's posting date (ISO string) if available

    # Opportunity classification (re-scope Phase 1) — filled by classify.enrich in the
    # pipeline seam, not by sources. Multiple non-exclusive signals/domains/techs per item.
    signals: list[str] = field(default_factory=list)       # build_request, paid, competition, …
    domains: list[str] = field(default_factory=list)        # ai, ml, cybersecurity, automation, n8n, …
    technologies: list[str] = field(default_factory=list)   # n8n, python, llm, langchain, …
    problem: str | None = None                              # one-line "what to build" (LLM, Phase 8)
    relevance: int = 0                                      # deterministic signal strength; pipeline gate
