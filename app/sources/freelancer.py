"""Freelancer.com source (Wave 9) — real client projects with a stated budget, keyless public API.

This is the most direct "I get the task, I build it, I deliver it" feed: each row is an actual client
brief (website, landing page, scraper, automation, AI agent...) with a fixed budget. The budget is an
EARNABLE reward (structured field → reward_rank 2). Hourly, NDA/non-public, stale and crowded
(too many bids) projects are dropped; bid count rides the description so the deterministic self-score
can reward low competition. Non-USD/INR/EUR/GBP budgets are converted to USD with Freelancer's own
exchange rate. Fails soft per query.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
import re

from ._jobutil import strip_html
from .base import Source

# A project counts as software-buildable only if one of Freelancer's own skill tags says so.
_BUILD_SKILL_RE = re.compile(
    r"^(php|python|javascript|typescript|react\w*|node\.?js|angular\w*|vue\.?js|next\.?js|html\d*|css\d*|"
    r"wordpress|woocommerce|shopify|wix|webflow|magento|laravel|django|flask|fastapi|ruby( on rails)?|"
    r"java|c#|c\+\+|\.net|asp\.net|golang|rust|kotlin|swift|flutter|android|ios|mobile app development|"
    r"website (development|design)|web (development|design|scraping|programming)|software development|"
    r"software architecture|api|rest api|graphql|automation|python automation|web scraping|data scraping|"
    r"machine learning|deep learning|artificial intelligence|chatbot|openai|llm|nlp|computer vision|"
    r"data science|data mining|sql|mysql|postgresql|mongodb|firebase|aws|docker|linux|devops|"
    r"e-?commerce|user interface|ui / ux|zapier|n8n|google sheets|excel automation|scripting|"
    r"selenium|blockchain|smart contracts?|solidity)$", re.IGNORECASE)
_NON_TECH_RE = re.compile(
    r"\b(architect\w*|interior|revit|autocad|3d|graphic|logo|illustrat\w*|photoshop|translat\w*|"
    r"copywrit\w*|proofread\w*|voice\s?over|video edit\w*|animation|data entry|book|packaging|"
    r"floor plan|schematic|pcb|hindi|arabic|spanish|french|german)\b", re.IGNORECASE)

_API = "https://www.freelancer.com/api/projects/0.1/projects/active/"
_BASE = "https://www.freelancer.com/projects/"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
       "Accept": "application/json"}
_NATIVE = {"USD", "INR", "EUR", "GBP"}
_MAX_AGE_DAYS = 14


def to_item(p: dict, now: float | None = None) -> RawItem | None:
    """One Freelancer project dict → RawItem, or None when unsuitable (pure; unit-tested)."""
    if not isinstance(p, dict) or not p.get("title") or not p.get("seo_url"):
        return None
    if p.get("type") != "fixed" or p.get("nonpublic") or p.get("deleted"):
        return None
    up = p.get("upgrades") or {}
    if up.get("NDA") or up.get("nonpublic") or up.get("sealed"):
        return None
    now = now if now is not None else time.time()
    submitted = p.get("time_submitted") or 0
    if submitted and (now - submitted) > _MAX_AGE_DAYS * 86400:
        return None
    bids = int((p.get("bid_stats") or {}).get("bid_count") or 0)
    if bids > settings.freelancer_max_bids:
        return None

    cur = p.get("currency") or {}
    code = (cur.get("code") or "USD").upper()
    b = p.get("budget") or {}
    lo, hi = float(b.get("minimum") or 0), float(b.get("maximum") or 0)
    amount = round((lo + hi) / 2) if lo and hi else (lo or hi)
    if not amount:
        return None
    if code not in _NATIVE:
        amount, code = round(amount * float(cur.get("exchange_rate") or 0), 2), "USD"
        if not amount:
            return None
    if code == "USD" and amount < settings.freelancer_min_usd:
        return None

    skills = [j.get("name") for j in (p.get("jobs") or []) if isinstance(j, dict) and j.get("name")]
    # Freelancer's search is fuzzy ("website design" also returns architecture/logo/translation gigs),
    # so keep only software-buildable briefs: tech-relevant AND not dominated by non-software work.
    if not any(_BUILD_SKILL_RE.search(s) for s in skills) or _NON_TECH_RE.search(p["title"]):
        return None
    usd_est = amount * float(cur.get("exchange_rate") or (1.0 if code == "USD" else 0.0))
    if usd_est < settings.freelancer_min_usd:
        return None
    sign = cur.get("sign") or ""
    head = (f"Client budget {sign}{int(lo):,}-{sign}{int(hi):,} (fixed price). " if lo and hi and lo != hi
            else f"Client budget {sign}{int(amount):,} (fixed price). ")
    head += f"{bids} bids so far. "
    if skills:
        head += "Skills: " + ", ".join(skills[:8]) + ". "
    desc = head + (strip_html(p.get("description") or p.get("preview_description"), 1500) or "")
    url = _BASE + p["seo_url"]
    posted = time.strftime("%Y-%m-%d", time.gmtime(submitted)) if submitted else None
    return RawItem(
        source_name="freelancer", source_url=url, canonical_url=url, title=p["title"].strip(),
        default_category="freelance-gig", description=desc[:1900], raw_tags=skills[:8],
        raw_reward_text=head.strip()[:80], reward_amount=float(amount), reward_currency=code,
        reward_rank=2, posted_date=posted,
    )


class FreelancerSource(Source):
    name = "freelancer"
    default_category = "freelance-gig"
    section = "ideas"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.freelancer_enabled:
            return
        seen: set[str] = set()
        try:
            for q in settings.freelancer_queries:
                try:
                    data = self._client.get_json(_API, headers=_UA, params={
                        "query": q, "limit": settings.freelancer_max_per_query * 2, "compact": "true",
                        "job_details": "true", "full_description": "true",
                        "sort_field": "time_updated", "project_types[]": "fixed"})
                except Exception as exc:
                    print(f"[scrape] source={self.name}: query {q!r} skipped ({type(exc).__name__}: {exc})")
                    continue
                projects = ((data or {}).get("result") or {}).get("projects") or []
                kept = 0
                for p in projects:
                    if kept >= settings.freelancer_max_per_query:
                        break
                    item = to_item(p)
                    if item and item.canonical_url not in seen:
                        seen.add(item.canonical_url)
                        kept += 1
                        yield item
        finally:
            if self._owns_client:
                self._client.close()
