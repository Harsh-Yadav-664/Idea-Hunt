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

    # Timing
    posted_date: str | None = None       # source's posting date (ISO string) if available

    # Opportunity classification (re-scope Phase 1) — filled by classify.enrich in the
    # pipeline seam, not by sources. Multiple non-exclusive signals/domains/techs per item.
    signals: list[str] = field(default_factory=list)       # build_request, paid, competition, …
    domains: list[str] = field(default_factory=list)        # ai, ml, cybersecurity, automation, n8n, …
    technologies: list[str] = field(default_factory=list)   # n8n, python, llm, langchain, …
    problem: str | None = None                              # one-line "what to build" (LLM, Phase 8)
    relevance: int = 0                                      # deterministic signal strength; pipeline gate
