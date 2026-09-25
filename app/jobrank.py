"""Deterministic job priority (Wave 10) — how worth-applying-to a posting is, with NO LLM.

The owner is a 2027 graduate in 7th semester. Priority for full-time roles they are eligible for; then
internships, especially ones that can turn into a PPO (pre-placement offer) and winter / 6-month
internships that fit the final semester. A posting ranks higher when it is:

  fit          résumé fit (LLM match_score when rated, else the free résumé-skill prescore)
  fresh        posted recently (early applicants get read)
  grad fit     explicitly open to the 2027 batch, or clearly fresher / new-grad friendly
  company      a big / well-known company (deterministic list + employer size)
  package      a good salary / stipend (normalized to ₹ per year / per month)
  competition  few applicants, when the source says
  trust        posted on the company's own careers site / ATS rather than an aggregator
  internships  + PPO mention, + winter / 6-month timing, − summer-2027 (usually for 2028 grads)

Everything here is pure and computed at read time, so ranking works even when the free LLM quota is
gone. `rank_job(row, profile)` returns the score (0-100), a label, and the parts for the card tooltip.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from .jobquality import _LEGAL_SUFFIXES, _norm_tokens, prescore, role_kind
from .sources._jobutil import min_years_required

_LEVEL2_RE = re.compile(r"\b(ii|2)\b(?!\s*(?:years?|yrs?|months?))", re.IGNORECASE)

# ── big / well-known companies ───────────────────────────────────────────────────────────
# Token-prefix match on the normalized company name ("Amazon Development Centre India" → "amazon …").
_BIG = {
    # global tech
    "google", "alphabet", "microsoft", "amazon", "aws", "apple", "meta", "facebook", "netflix", "nvidia",
    "adobe", "salesforce", "oracle", "ibm", "intel", "amd", "advanced micro devices", "qualcomm", "cisco",
    "sap", "vmware", "broadcom", "uber", "airbnb", "linkedin", "atlassian", "stripe", "databricks",
    "snowflake", "servicenow", "workday", "paypal", "intuit", "expedia", "booking", "ebay", "spotify",
    "twitter", "x corp", "bytedance", "tiktok", "tesla", "openai", "anthropic", "deepmind", "samsung",
    "lg", "sony", "dell", "hp", "hewlett packard", "hpe", "juniper", "arista", "nokia", "ericsson",
    "motorola solutions", "micron", "texas instruments", "analog devices", "nxp", "kla", "applied materials",
    "cadence", "synopsys", "crowdstrike", "palo alto networks", "zscaler", "okta", "mongodb", "gitlab",
    "rubrik", "nutanix", "cloudflare", "datadog", "elastic", "twilio", "coinbase", "pinterest", "reddit",
    "dropbox", "figma", "notion", "canva", "grab", "wise", "autodesk", "thomson reuters", "siemens",
    "bosch", "philips", "honeywell", "schneider electric", "abb", "general electric", "ge healthcare",
    "disney", "warner bros", "pfizer", "medtronic", "caterpillar", "athenahealth",
    # finance
    "visa", "mastercard", "american express", "goldman sachs", "jpmorgan", "jp morgan", "jpmorgan chase",
    "morgan stanley", "citi", "citigroup", "citibank", "deutsche bank", "barclays", "hsbc", "blackrock",
    "wells fargo", "bank of america", "state street", "fidelity", "ubs", "nomura", "de shaw", "d e shaw",
    "tower research", "optiver", "jane street", "citadel", "two sigma", "graviton", "quadeye",
    # retail / consumer tech with big India centres
    "walmart", "target", "lowes", "lowe s", "tesco", "jll",
    # India product & unicorns
    "flipkart", "myntra", "swiggy", "zomato", "eternal", "phonepe", "paytm", "razorpay", "meesho", "cred",
    "zerodha", "groww", "ola", "zoho", "freshworks", "postman", "browserstack", "inmobi", "sharechat",
    "dream11", "dream sports", "zepto", "nykaa", "policybazaar", "pine labs", "juspay", "sarvam",
    "upstox", "urban company", "makemytrip", "oyo", "delhivery", "lenskart", "physicswallah",
    # IT services & consulting (mass freshers hiring)
    "infosys", "tcs", "tata consultancy", "wipro", "hcl", "hcltech", "tech mahindra", "accenture",
    "deloitte", "pwc", "kpmg", "ey", "ernst young", "capgemini", "cognizant", "ltimindtree", "mindtree",
    "l t technology services", "persistent", "mphasis", "hexaware",
}
_BIG_TOKENS = sorted((tuple(b.split()) for b in _BIG), key=len, reverse=True)
_SIZE_RE = re.compile(r"company size:\s*([\d,]+)\s*(?:\+|to|-)?\s*([\d,]*)", re.IGNORECASE)


def company_tier(company: str | None, description: str = "", llm_tier: str | None = None) -> str | None:
    """big | mid | small | startup | None. Deterministic list first, then an employer-size hint in the
    description ("Company size: 10,000+ employees"), then the LLM's own tier."""
    toks = tuple(_norm_tokens(company or "", _LEGAL_SUFFIXES).split())
    if toks:
        for big in _BIG_TOKENS:
            if toks[: len(big)] == big:
                return "big"
    m = _SIZE_RE.search(description or "")
    if m:
        lo = int(m.group(1).replace(",", "") or 0)
        if lo >= 5000:
            return "big"
        if lo >= 200:
            return "mid"
        return "small"
    return llm_tier


# ── package ──────────────────────────────────────────────────────────────────────────────
_FX_INR = {"INR": 1.0, "USD": 84.0, "EUR": 91.0, "GBP": 107.0, "CAD": 61.0, "AUD": 55.0, "SGD": 63.0}
_MONTHLY_RE = re.compile(r"/\s*mo(nth)?\b|per month|a month|monthly|stipend|/month", re.IGNORECASE)
_HOURLY_RE = re.compile(r"/\s*h(ou)?r\b|per hour|hourly|an hour", re.IGNORECASE)
_YEARLY_RE = re.compile(r"\blpa\b|lakhs? per annum|per annum|/\s*y(ea)?r\b|per year|annual|ctc|\bpa\b", re.IGNORECASE)


def package(amount: float | None, currency: str | None, text: str = "",
            internship: bool = False, period: str | None = None) -> tuple[float | None, str, str | None]:
    """(yearly_inr, label, period) for a salary/stipend figure. period: year | month | None."""
    if not amount or amount <= 0:
        return None, "", None
    cur = (currency or "INR").upper()
    if cur in ("USD", "EUR", "GBP") and amount > 1_000_000:
        cur = "INR"  # a "37,00,000" CTC mis-tagged as dollars by a free-text parse; no fresher earns $1M+
    fx = _FX_INR.get(cur)
    if fx is None:
        return None, "", None
    per = period
    if per not in ("year", "month", "hour"):
        if _HOURLY_RE.search(text or ""):
            per = "hour"
        elif _MONTHLY_RE.search(text or ""):
            per = "month"
        elif _YEARLY_RE.search(text or ""):
            per = "year"
        elif cur == "INR":
            per = "month" if amount < 150_000 else "year"
        else:
            per = "hour" if amount < 250 else "month" if amount < 15_000 else "year"
    monthly_inr = amount * fx * (160 if per == "hour" else 1) if per in ("month", "hour") else amount * fx / 12
    yearly_inr = monthly_inr * 12
    if internship or per in ("month", "hour"):
        if cur == "INR":
            label = f"₹{monthly_inr / 1000:.0f}k/mo" if monthly_inr >= 1000 else f"₹{monthly_inr:.0f}/mo"
        else:
            sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(cur, cur + " ")
            label = f"{sym}{amount:,.0f}/{'hr' if per == 'hour' else 'mo'}"
        return yearly_inr, label, "month"
    if cur == "INR":
        return yearly_inr, f"₹{yearly_inr / 100_000:.1f} LPA".replace(".0 LPA", " LPA"), "year"
    sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(cur, cur + " ")
    return yearly_inr, f"{sym}{amount / 1000:.0f}k/yr", "year"


# ── freshness / grad fit / internship signals ────────────────────────────────────────────
def age_days(posted: str | None, first_seen: str | None = None, today: date | None = None) -> int | None:
    today = today or datetime.now(timezone.utc).date()
    for s in (posted, first_seen):
        s = (s or "")[:10]
        if len(s) == 10:
            try:
                return max(0, (today - date.fromisoformat(s)).days)
            except ValueError:
                continue
    return None


_FRESHER_RE = re.compile(
    r"\bfreshers?\b|\bnew[- ]?grad(uate)?s?\b|\bgraduate (engineer|trainee|program|programme|analyst|developer|hire)\b|"
    r"\bentry[- ]level\b|\bearly[- ]career\b|\bcampus (hire|hiring|recruit\w*)\b|\buniversity (grad|hire|graduate)s?\b|"
    r"\b0\s*[-–to]+\s*[12]\s*(yrs?|years?)\b|\b0\+?\s*(yrs?|years?)\b|\bno (prior )?experience\b|"
    r"\bjunior\b|\btrainee\b|\bassociate (software|data|ml|ai)\b|\bsde[- ]?(1|i)\b|\bsoftware engineer[- ]?(1|i)\b|"
    r"\bengineer i\b|\bgraduate\b|\bcollege\b", re.IGNORECASE)


def grad_fit(title: str, description: str, grad_year: int) -> str:
    """'explicit' (names the owner's batch) | 'fresher' (clearly new-grad friendly) | 'unknown'."""
    text = f"{title or ''} {description or ''}"
    if re.search(rf"\b{grad_year}\b", text) and re.search(
            rf"(batch|class of|graduat\w*|pass(ing)?[- ]?out|{grad_year}\s*(grads?|graduates|passouts?))[^.]{{0,40}}{grad_year}|"
            rf"{grad_year}[^.]{{0,25}}(batch|grads?|graduat\w*|pass(ing)?[- ]?outs?|intern\w*|new grad)", text, re.I):
        return "explicit"
    if _FRESHER_RE.search(text):
        return "fresher"
    return "unknown"


_PPO_RE = re.compile(
    r"\bppo\b|pre[- ]placement offer|with (a )?job offer|job offer after|full[- ]time (offer|conversion|role) (based on|after|upon|on)|"
    r"conver(t|sion)\w* (in)?to (a )?full[- ]time|return offer|chance of (a )?full[- ]time|"
    r"(may|can|could) lead to (a )?full[- ]time|potential (for )?full[- ]time", re.IGNORECASE)
_WINTER_RE = re.compile(
    r"\bwinter\b|\b(6|six)[- ]?months?\b|\bjan(uary)?\s*(20)?27\b|\bdec(ember)?\s*(20)?26\b|\bspring\s*(20)?27\b|"
    r"\bfall\s*(20)?26\b|\bfinal (semester|year) intern", re.IGNORECASE)
_SUMMER27_RE = re.compile(r"\bsummer\s*(20)?27\b|\bmay\s*(20)?27\b|\bjune?\s*(20)?27\b", re.IGNORECASE)


def internship_signals(title: str, description: str) -> dict:
    text = f"{title or ''} {description or ''}"
    return {
        "ppo": bool(_PPO_RE.search(text)),
        "winter": bool(_WINTER_RE.search(text)),
        "summer27": bool(_SUMMER27_RE.search(text)) and not _WINTER_RE.search(text),
    }


_APPLICANTS_RE = re.compile(r"(\d[\d,]*)\s*(applicants|applications|registrations|registered)", re.IGNORECASE)
_OFFICIAL = {"greenhouse", "lever", "ashby", "workday", "smartrecruiters", "amazon", "google"}
_BOARDS = {"linkedin", "internshala", "unstop", "indeed", "naukri", "simplify", "wellfound", "cutshort"}


def is_internship(row: dict) -> bool:
    rt = row.get("role_type")
    if rt:
        return rt == "internship"
    return role_kind(row.get("title") or "") == "internship"


def rank_job(row: dict, profile: dict, today: date | None = None) -> dict:
    """Priority 0-100 + label + parts + the display facts the job card needs."""
    title, desc = row.get("title") or "", row.get("description") or ""
    grad_year = int(profile.get("grad_year") or 2027)
    intern = is_internship(row)
    parts: dict[str, float] = {}

    if row.get("match_score") is not None:
        fit = float(row["match_score"])
    else:
        fit = float(prescore(title, desc, profile.get("resume_text") or "", profile.get("preferred_roles") or ""))
    parts["fit"] = round(0.35 * fit, 1)  # résumé fit drives selection chances the most

    age = age_days(row.get("posted_date"), row.get("first_seen_at"), today)
    parts["fresh"] = (8.0 if age is None else 20.0 if age <= 2 else 16.0 if age <= 7 else 12.0 if age <= 14
                      else 7.0 if age <= 30 else 3.0 if age <= 45 else 0.0)

    gfit = grad_fit(title, desc, grad_year)
    parts["grad_fit"] = {"explicit": 15.0, "fresher": 11.0}.get(gfit, 6.0)
    # Experience asks a fresher can rarely meet: "1-2 years" roles and level-II titles (except Google,
    # where Software Engineer II is the new-grad level). 3+ years / level III are dropped at ingest.
    years = min_years_required(desc)
    if years is not None and years >= 1 and gfit != "explicit":
        parts["experience"] = -6.0 if years == 1 else -12.0
    if _LEVEL2_RE.search(title) and "google" not in (row.get("sources") or "") and gfit == "unknown":
        parts["level"] = -8.0

    tier = company_tier(row.get("company"), desc, row.get("company_tier"))
    parts["company"] = {"big": 12.0, "mid": 8.0, "small": 4.0, "startup": 4.0}.get(tier or "", 5.0)

    yearly, pay_label, _ = package(row.get("valuation_amount"), row.get("valuation_currency"), desc, intern)
    if yearly is None:
        parts["package"] = 4.0
    elif intern:
        monthly = yearly / 12
        parts["package"] = (10.0 if monthly >= 50_000 else 7.0 if monthly >= 25_000 else 4.0 if monthly >= 10_000
                            else 1.0 if monthly >= 5_000 else -4.0)  # a ₹1-4k "stipend" is effectively unpaid
    else:
        parts["package"] = 10.0 if yearly >= 2_000_000 else 8.0 if yearly >= 1_200_000 else 6.0 if yearly >= 600_000 else 3.0
    if intern and re.search(r"\bunpaid\b|\bno stipend\b|\bvolunteer\b", desc, re.IGNORECASE):
        parts["package"] = -6.0

    m = _APPLICANTS_RE.search(desc)
    applicants = int(m.group(1).replace(",", "")) if m else None
    parts["competition"] = (3.0 if applicants is None else 5.0 if applicants <= 25 else 3.0 if applicants <= 100
                            else 1.0 if applicants <= 300 else 0.0)

    srcs = set((row.get("sources") or "").split(","))
    parts["trust"] = 5.0 if srcs & _OFFICIAL else 4.0 if srcs & _BOARDS else 3.0

    sig = internship_signals(title, desc) if intern else {"ppo": False, "winter": False, "summer27": False}
    if not intern:
        parts["role"] = 6.0  # the owner is in 7th sem: an eligible full-time role beats an internship
    else:
        parts["ppo"] = 8.0 if sig["ppo"] else 0.0
        parts["timing"] = 6.0 if sig["winter"] else (-6.0 if sig["summer27"] else 0.0)

    if row.get("is_opportunity") == 1:
        parts["verified"] = 5.0  # the LLM read it against the résumé and confirmed eligibility

    score = max(0.0, min(100.0, sum(parts.values())))
    label = "Top pick" if score >= 72 else "Strong" if score >= 60 else "Good" if score >= 48 else "Fair"
    return {
        "score": round(score), "label": label, "parts": parts, "internship": intern,
        "age_days": age, "grad_fit": gfit, "company_tier": tier, "pay_label": pay_label,
        "yearly_inr": yearly, "applicants": applicants, "ppo": sig["ppo"], "winter": sig["winter"],
        "summer27": sig["summer27"],
    }
