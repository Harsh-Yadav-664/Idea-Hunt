"""Category classification — §9.

A single listing can plausibly sit in two buckets — a GitHub issue with a bounty is
both "open source" and "paid bounty" — so category is resolved reward-first,
source-second:

  1. Any confirmed monetary reward → `paid-bounty`, whatever source found it.
  2. Otherwise the source's own default, carried on RawItem.default_category
     (GitHub help-wanted → `opensource`, Kaggle/Zindi → `competition`,
     LinkedIn/RSS → `company-job`, Reddit → `freelance-gig`).

Category is decided at ingest time and stored on the row, never recomputed at query
time (§9). The one exception is rule 3: a later observation that attaches a reward to a
previously reward-less item re-runs rule 1 and upgrades it to `paid-bounty`. That
upgrade lives in `db.merge_into_item` — the only place a stored reward ever changes —
while this module owns the first-ingest decision. Both key off the same presence signal,
so category and reward can never contradict each other.
"""

from __future__ import annotations

# The reward-first bucket (§9 rule 1). The other four slugs are source defaults set by
# each source and carried on RawItem.default_category — not enumerated here, so adding a
# source with a new default needs no change to this module.
PAID_BOUNTY = "paid-bounty"


def resolve_category(default_category: str, reward_amount: float | None) -> str:
    """Category for an item at ingest: `paid-bounty` if it carries a confirmed monetary
    reward (rule 1), else the source default (rule 2).

    `reward_amount is not None` is the presence signal — the exact test `db.insert_item`
    uses to decide a reward is present and to set `reward_rank` — so the stored category
    and the stored reward stay in lockstep.
    """
    if reward_amount is not None:
        return PAID_BOUNTY
    return default_category
