"""Reward parsing — pull a rough (amount, currency) out of free text.

Deliberately best-effort for Phase 1 (the build plan says reward parsing can be
rough here). Handles the shapes actually seen in GitHub issue titles and, crucially,
in *label names* — real bounties are often encoded as a label like `reward-100-usd`
rather than "$100" in the title:

    $200   $1,000   $1.5k   ₹50,000        (symbol-prefixed)
    500 USD   2k USD   reward-100-usd      (amount then code, any of space/-/_)
    USD 100   usd-100                      (code then amount)

Whichever match comes first wins.

Two public functions:
  parse_reward()     — earnable project/bounty prices only (competition prizes, freelance
                       budgets, GitHub bounty labels). Skips salary and valuation context.
  parse_valuation()  — reference/historical business figures only ("sold for $50k",
                       "ARR $10k"). Stored separately; never treated as an earnable reward.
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

# ── Valuation context: amounts that are reference/historical figures, NOT earnable ──────
# "sold for $50k", "acquired for $2M", "raised $500k", "valued at $1M", "worth $X",
# "ARR of $10k", "MRR $5k", "$10k/mo revenue", "bootstrapped to $X", "grew to $X",
# "funded at $X", "exit at $X".  These are business-context numbers — interesting as
# *valuation* signal but must NOT be stored as earnable project rewards.
_VALUATION_CTX_RE = re.compile(
    r"sold\s+(?:it\s+)?for|acquired\s+for|raised|valued\s+at|\bworth\b"
    r"|\bARR\b|\bMRR\b|revenue\s+of|monthly\s+revenue|annual\s+revenue"
    r"|bootstrapped\s+to|grew\s+to|grew\s+(?:it\s+)?to|funded|valuation"
    r"|exit\s+(?:at|for)|acquisition\s+(?:at|for)|profit\s+of"
    r"|makes?\s+\$|earning\s+\$|earn(?:ed|ing)\s+\$|generates?\s+\$",
    re.IGNORECASE,
)


def _is_salary_context(text: str, start: int, end: int) -> bool:
    """True if the money match at [start:end] is framed as employment compensation."""
    window = text[max(0, start - 28):end + 18]
    return bool(_SALARY_CTX_RE.search(window))


def _is_valuation_context(text: str, start: int, end: int) -> bool:
    """True if the money match is a reference/historical business figure, not a bounty."""
    window = text[max(0, start - 40):end + 20]
    return bool(_VALUATION_CTX_RE.search(window))


# Below these per-currency floors, a number in free text is almost never a *build reward* —
# it's a price point ("$10/mo"), a per-call cost, a version ("v0.5"), or similar prose noise
# that used to slip through as a fake "$10"/"£5" reward. Real project/bounty prices clear them
# comfortably; a borderline figure below the floor is dropped rather than surfaced as a
# misleading reward (a reward is an optional ranking signal, never a hard filter — so dropping
# a marginal one costs nothing). Per-currency because a ₹500 figure and a $500 figure are worlds
# apart. Override intent, not magnitude, is out of scope for this rough Phase-1 parser.
_MIN_REWARD: dict[str, float] = {"USD": 20.0, "EUR": 20.0, "GBP": 20.0, "INR": 1500.0}


def _parse_first_amount(
    *texts: str | None,
    skip_salary: bool = True,
    skip_valuation: bool = True,
    require_valuation: bool = False,
) -> tuple[float | None, str | None, str | None]:
    """Shared scanner used by both parse_reward() and parse_valuation()."""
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
                continue
            if amount < _MIN_REWARD.get(currency, 0.0):
                continue
            if skip_salary and _is_salary_context(text, m.start(), m.end()):
                continue
            is_val_ctx = _is_valuation_context(text, m.start(), m.end())
            if require_valuation and not is_val_ctx:
                continue
            if skip_valuation and is_val_ctx:
                continue
            return amount, currency, m.group(0).strip()

    return None, None, None


def parse_reward(*texts: str | None) -> tuple[float | None, str | None, str | None]:
    """Return (amount, currency_code, matched_text) for the first *earnable* project price.

    Salary/wage/compensation figures are skipped (employment pay is not a build reward).
    Valuation/historical amounts ("sold for $X", "ARR $Xk") are also skipped — those are
    stored separately via parse_valuation(). Returns (None, None, None) when nothing looks
    like an earnable project/product/bounty price.
    """
    return _parse_first_amount(*texts, skip_salary=True, skip_valuation=True)


def parse_valuation(*texts: str | None) -> tuple[float | None, str | None, str | None]:
    """Return (amount, currency_code, matched_text) for the first *reference valuation* found.

    Specifically targets amounts framed as historical or business-context figures:
    "sold for $50k", "ARR $10k/mo", "raised $500k", "valued at $2M", etc.
    These are NOT earnable rewards — they are signals about the market value of a
    tool/project type, useful as context but kept in a separate DB column.
    Returns (None, None, None) when no valuation-context amount is found.
    """
    return _parse_first_amount(*texts, skip_salary=True, skip_valuation=False,
                               require_valuation=True)


def parse_any_amount(*texts: str | None) -> tuple[float | None, str | None, str | None]:
    """Return (amount, currency_code, matched_text) for the first non-salary amount, whatever
    its context. This is the Wave-3 default for *free-text* sources (HN/Reddit bodies, GitHub
    titles): a bare "$100 to build X" is real money evidence but NOT a trustworthy earnable
    reward, so it seeds `valuation_amount` (grey) and the AI decides earnable-vs-valuation later.
    Only salary/wage figures are still skipped — employment pay is never money you earn by
    building. Returns (None, None, None) when nothing money-shaped clears the per-currency floor.
    """
    return _parse_first_amount(*texts, skip_salary=True, skip_valuation=False,
                               require_valuation=False)
