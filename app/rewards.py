"""Reward parsing — pull a rough (amount, currency) out of free text.

Deliberately best-effort for Phase 1 (the build plan says reward parsing can be
rough here). Handles the shapes actually seen in GitHub issue titles and, crucially,
in *label names* — real bounties are often encoded as a label like `reward-100-usd`
rather than "$100" in the title:

    $200   $1,000   $1.5k   ₹50,000        (symbol-prefixed)
    500 USD   2k USD   reward-100-usd      (amount then code, any of space/-/_)
    USD 100   usd-100                      (code then amount)

Whichever match comes first wins.
"""

from __future__ import annotations

import re

_SYMBOL_TO_CODE = {"$": "USD", "₹": "INR", "€": "EUR", "£": "GBP"}
# Magnitude suffixes: "$130k" → 130,000, "$1.5M" → 1,500,000, "$2B" → 2,000,000,000.
# Handling M/B (not just k) matters because job-post bodies write salaries and funding
# as "$1M"/"$180k"; without M, "$1M ARR" used to collapse to a garbage reward of "1".
_MULTIPLIER = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}

_NUM = r"\d[\d,]*(?:\.\d+)?"
_CODES = "USD|INR|EUR|GBP"

# Three shapes, tried left-to-right at each scan position. The separator class
# [\s\-_]* between amount and code is what lets `reward-100-usd` parse. The magnitude
# suffix must be ATTACHED to the number (no space) — otherwise "$500 bounty" would eat
# the "b" of "bounty" as a billions suffix and report $500,000,000,000.
_AMOUNT_RE = re.compile(
    rf"(?P<sym>[$₹€£])\s?(?P<n1>{_NUM})(?P<k1>[kKmMbB])?"
    rf"|(?P<n2>{_NUM})(?P<k2>[kKmMbB])?[\s\-_]*(?P<code2>{_CODES})"
    rf"|(?P<code3>{_CODES})[\s\-_]*(?P<n3>{_NUM})(?P<k3>[kKmMbB])?",
    re.IGNORECASE,
)

# A price next to any of these is COMPENSATION for a person's time (a salary/wage),
# not a reward for building a thing. Per the project's core directive, employment pay
# must never be treated as a project/bounty price — so a money match sitting in this
# context is skipped and we keep scanning for a real project/product/bounty price.
#   "$180k/yr", "$50/hr", "$120k per year", "salary: $130k", "$100k base", "OTE $200k"
# Deliberately NOT here: "/mo" and "/month" — a recurring SaaS/workflow price ("$100/mo")
# is a legitimate product price the radar wants to surface.
_SALARY_CTX_RE = re.compile(
    r"salar|compensat|\bcomp\b|\bOTE\b|equit|base\s+(?:pay|salary)|\bbase\b|401k"
    r"|/\s*(?:hr|hour|yr|year|wk|week|annum)|per\s+(?:hour|year|annum|week)"
    r"|hourly|annually|annual|p\.a\.|\bwage",
    re.IGNORECASE,
)


def _is_salary_context(text: str, start: int, end: int) -> bool:
    """True if the money match at [start:end] is framed as employment compensation."""
    window = text[max(0, start - 28):end + 18]
    return bool(_SALARY_CTX_RE.search(window))


# Below these per-currency floors, a number in free text is almost never a *build reward* —
# it's a price point ("$10/mo"), a per-call cost, a version ("v0.5"), or similar prose noise
# that used to slip through as a fake "$10"/"£5" reward. Real project/bounty prices clear them
# comfortably; a borderline figure below the floor is dropped rather than surfaced as a
# misleading reward (a reward is an optional ranking signal, never a hard filter — so dropping
# a marginal one costs nothing). Per-currency because a ₹500 figure and a $500 figure are worlds
# apart. Override intent, not magnitude, is out of scope for this rough Phase-1 parser.
_MIN_REWARD: dict[str, float] = {"USD": 20.0, "EUR": 20.0, "GBP": 20.0, "INR": 1500.0}


def parse_reward(*texts: str | None) -> tuple[float | None, str | None, str | None]:
    """Return (amount, currency_code, matched_text) for the first *project* price found.

    Salary/wage/compensation figures are skipped (employment pay is not a build reward).
    Returns (None, None, None) when nothing looks like a project/product/bounty price.
    """
    for text in texts:
        if not text:
            continue
        for m in _AMOUNT_RE.finditer(text):
            if m.group("sym"):
                currency = _SYMBOL_TO_CODE[m.group("sym")]
                number, suffix = m.group("n1"), m.group("k1")
            elif m.group("code2"):
                currency = m.group("code2").upper()
                number, suffix = m.group("n2"), m.group("k2")
            else:
                currency = m.group("code3").upper()
                number, suffix = m.group("n3"), m.group("k3")

            amount = float(number.replace(",", ""))
            if suffix:
                amount *= _MULTIPLIER[suffix.lower()]
            if amount <= 0:
                continue  # "$0" / "0 USD" is not a reward — keep scanning
            if amount < _MIN_REWARD.get(currency, 0.0):
                continue  # too small to be a credible build reward (prose price/version)
            if _is_salary_context(text, m.start(), m.end()):
                continue  # employment pay, not a project price — keep scanning
            return amount, currency, m.group(0).strip()

    return None, None, None
