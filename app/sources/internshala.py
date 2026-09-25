"""Internshala job source (Wave 8) — India's biggest fresher/intern board, server-rendered HTML.

No browser needed: category listing pages (`/fresher-jobs/<cat>/`, `/internships/<cat>/`) return ~50
cards each in plain HTML. Jobs paths come first (the user prefers jobs in 7th sem). Pay rides
`valuation_amount` (INR, grey reference — never an earnable reward). Internship titles are suffixed
"(Internship)" so downstream role detection works even when Internshala's title omits the word.
Fails soft per page (a layout change / block yields nothing, never a dead row).
"""

from __future__ import annotations

import html as htmllib
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import clean_ws, strip_html
from .base import Source

_BASE = "https://internshala.com"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/124.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}

_CARD_SPLIT = re.compile(r'(?=<div class="container-fluid individual_internship)')
_HREF_RE = re.compile(r"data-href=['\"]([^'\"]+)['\"]")
_TITLE_RE = re.compile(r'class="job-title-href"[^>]*>(.*?)</a>', re.S)
_COMPANY_RE = re.compile(r'<p class="company-name">(.*?)</p>', re.S)
_LOC_RE = re.compile(r'<(p|div) class="row-1-item\s+locations">(.*?)</(?:p|div)>', re.S)
_MONEY_RE = re.compile(r"₹\s*([\d,]+)(?:\s*-\s*([\d,]+))?")
_PERIOD_RE = re.compile(r"/\s*(year|month|week)", re.I)
_POSTED_RE = re.compile(r'class="status-[a-z]+"><i[^>]*></i><span>(.*?)</span>', re.S)
_EXP_RE = re.compile(r"(No experience required|\d+\s*(?:-\s*\d+)?\s*years?)", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(fragment: str) -> str:
    return clean_ws(htmllib.unescape(_TAG_RE.sub(" ", fragment or "")))


def _relative_to_date(text: str, today: datetime | None = None) -> str | None:
    """'3 days ago' / '2 weeks ago' / 'Today' / 'Few hours ago' → ISO day. None if unparseable."""
    now = today or datetime.now(timezone.utc)
    t = (text or "").strip().lower()
    if not t:
        return None
    if "today" in t or "just now" in t or "hour" in t or "minute" in t:
        return now.date().isoformat()
    m = re.search(r"(\d+)\s*(day|week|month)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    days = n * {"day": 1, "week": 7, "month": 30}[unit]
    return (now - timedelta(days=days)).date().isoformat()


def parse_cards(page_html: str, *, internship: bool, today: datetime | None = None) -> list[RawItem]:
    """Pure HTML → RawItems (unit-tested offline). Skips any card missing an href/title/company."""
    out: list[RawItem] = []
    for card in _CARD_SPLIT.split(page_html)[1:]:
        href = _HREF_RE.search(card)
        title = _TITLE_RE.search(card)
        company = _COMPANY_RE.search(card)
        if not (href and title and company):
            continue
        url = _BASE + href.group(1)
        t = _text(title.group(1))
        if internship and not re.search(r"intern", t, re.I):
            t = f"{t} (Internship)"
        loc_m = _LOC_RE.search(card)
        location = re.sub(r"\s+,", ",", _text(loc_m.group(2))) if loc_m else ""
        wfh = bool(re.search(r"work from home|remote", location, re.I))
        money = _MONEY_RE.search(card)
        amount = float(money.group(1).replace(",", "")) if money else None
        period = _PERIOD_RE.search(card)
        exp = _EXP_RE.search(_text(card))
        posted = _POSTED_RE.search(card)
        snippet = strip_html(re.sub(r"<!--.*?-->", "", card, flags=re.S), 1200) or ""
        meta = []
        if amount:
            meta.append(f"Pay ₹{int(amount):,}" + (f"/{period.group(1).lower()}" if period else ""))
        if exp:
            meta.append(exp.group(1))
        desc = ("Internship. " if internship else "") + (" · ".join(meta) + ". " if meta else "") + snippet
        out.append(RawItem(
            source_name="internshala", source_url=url, canonical_url=url, title=t,
            default_category="company-job", section="jobs", description=desc[:1800],
            raw_reward_text=money.group(0) if money else None,
            valuation_amount=amount, valuation_currency="INR" if amount else None, reward_rank=0,
            company=_text(company.group(1)) or None,
            location=location or ("Work From Home" if wfh else "India"),
            work_mode="remote" if wfh else ("hybrid" if re.search(r"hybrid", location, re.I) else "onsite"),
            posted_date=_relative_to_date(posted.group(1), today) if posted else None,
        ))
    return out


class InternshalaSource(Source):
    name = "internshala"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.internshala_enabled:
            return
        seen: set[str] = set()
        try:
            for path in settings.internshala_paths:
                try:
                    page = self._client.get_text(f"{_BASE}/{path.strip('/')}/", headers=_UA)
                except Exception as exc:  # one blocked/changed page never kills the source
                    print(f"[scrape] source={self.name}: {path} skipped ({type(exc).__name__}: {exc})")
                    continue
                cards = parse_cards(page, internship=path.startswith("internships"))
                ppo_page = "ppo-true" in path
                for item in cards[: settings.internshala_max_per_page]:
                    if ppo_page:  # Internshala's "internship with job offer" filter = a PPO opportunity
                        item.description = "PPO: internship with a pre-placement offer (job offer). " + (item.description or "")
                    if item.canonical_url not in seen:
                        seen.add(item.canonical_url)
                        yield item
        finally:
            if self._owns_client:
                self._client.close()
