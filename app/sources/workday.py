"""Workday career sites (Wave 10) — big MNC careers pages, keyless JSON ("CXS" API).

Many large companies with big India engineering centres host careers on Workday (NVIDIA, Adobe,
Salesforce, Intel, Mastercard, Citi, Micron, eBay, Walmart-style retailers...). Every site exposes the
same public endpoints its own careers page calls:

    POST https://<tenant>.wd<N>.myworkdayjobs.com/wday/cxs/<tenant>/<site>/jobs      (search)
    GET  https://<tenant>.wd<N>.myworkdayjobs.com/wday/cxs/<tenant>/<site><path>     (detail)

Per company: read the location facets once to find India's id, run a few early-career searches inside
India, keep eligible tech roles (early-career first, newest first), then fetch details for the best few
(the description is what the experience / batch / scam checks read). Companies run in parallel, each on
its own client + host, so per-host politeness holds. Fails soft per company.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobpick import eligible, pick
from ._jobutil import strip_html, with_requirements, work_mode_from
from .base import Source

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
       "Accept": "application/json", "Content-Type": "application/json"}
_POSTED_RE = re.compile(r"(\d+)\+?\s*day", re.IGNORECASE)

from ..config import WORKDAY_DEFAULT_SITES as DEFAULT_SITES  # noqa: E402  (re-export for tests)


def parse_sites(spec: str) -> list[tuple[str, str, str, str]]:
    out = []
    for chunk in (spec or "").split(","):
        parts = [p.strip() for p in chunk.split("|")]
        if len(parts) == 4 and all(parts):
            out.append((parts[0], parts[1], parts[2], parts[3]))
    return out


def posted_on_to_date(text: str | None, today: datetime | None = None) -> str | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago' → ISO day."""
    now = today or datetime.now(timezone.utc)
    t = (text or "").lower()
    if not t:
        return None
    if "today" in t:
        return now.date().isoformat()
    if "yesterday" in t:
        return (now - timedelta(days=1)).date().isoformat()
    m = _POSTED_RE.search(t)
    if m:
        return (now - timedelta(days=int(m.group(1)))).date().isoformat()
    return None


def _find_facet(facets, want: str = "india") -> tuple[str, str] | None:
    """(facetParameter, id) of the facet value whose descriptor is India, searching nested groups."""
    for f in facets or []:
        param = f.get("facetParameter") or ""
        for v in f.get("values") or []:
            if (v.get("descriptor") or "").strip().lower() == want and v.get("id") and "ountry" in param:
                return param, v["id"]
            nested = _find_facet(v.get("values") and [v] or [], want) if v.get("facetParameter") else None
            if nested:
                return nested
    return None


class WorkdaySource(Source):
    name = "workday"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client  # tests inject one client; live runs use one per company (parallel)

    def fetch(self) -> Iterator[RawItem]:
        sites = parse_sites(settings.workday_sites)
        if not settings.workday_enabled or not sites:
            return
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="workday") as pool:
            for items in pool.map(self._company, sites):
                yield from items

    def _company(self, site: tuple[str, str, str, str]) -> list[RawItem]:
        name, tenant, n, site_id = site
        host = f"https://{tenant}.wd{n}.myworkdayjobs.com"
        api = f"{host}/wday/cxs/{tenant}/{site_id}"
        client = self._client or RateLimitedClient(0.4)
        try:
            try:
                first = client.post_json(f"{api}/jobs", json={"appliedFacets": {}, "limit": 1, "offset": 0,
                                                               "searchText": ""}, headers=_UA)
            except Exception as exc:
                print(f"[scrape] source={self.name}: {name} skipped ({type(exc).__name__}: {exc})")
                return []
            facet = _find_facet(first.get("facets"))
            applied = {facet[0]: [facet[1]]} if facet else {}
            found: dict[str, RawItem] = {}
            for q in settings.workday_queries:
                text = q if applied else f"{q} India"
                try:
                    data = client.post_json(f"{api}/jobs", json={"appliedFacets": applied, "limit": 20,
                                                                  "offset": 0, "searchText": text}, headers=_UA)
                except Exception:
                    continue
                for p in data.get("jobPostings") or []:
                    path = p.get("externalPath") or ""
                    if not path or path in found:
                        continue
                    loc = p.get("locationsText") or ""
                    if not applied and not re.search(r"india|bengaluru|bangalore|hyderabad|pune|gurgaon|"
                                                     r"gurugram|noida|chennai|mumbai|remote", f"{loc} {path}", re.I):
                        continue
                    found[path] = RawItem(
                        source_name=self.name, source_url=f"{host}/{site_id}{path}",
                        canonical_url=f"{host}/{site_id}{path}", title=(p.get("title") or "").strip(),
                        default_category=self.default_category, section="jobs", company=name,
                        location=loc if re.search(r"india|[a-z]", loc, re.I) and "Locations" not in loc
                        else "India", work_mode=work_mode_from(loc, p.get("title")),
                        posted_date=posted_on_to_date(p.get("postedOn")),
                    )
            # The list has no description, so over-pick, read details, then re-check eligibility (a
            # description often reveals "3+ years") before applying the per-company cap.
            cap = settings.workday_max_per_company
            candidates = pick(list(found.values()), cap * 2)
            for item in candidates:
                self._enrich(client, api, item)
            return [it for it in candidates if eligible(it)][:cap]
        finally:
            if self._client is None:
                client.close()

    def _enrich(self, client: RateLimitedClient, api: str, item: RawItem) -> None:
        path = item.canonical_url.split(".myworkdayjobs.com/", 1)[1].split("/", 1)[1]
        try:
            info = (client.get_json(f"{api}/{path}", headers=_UA) or {}).get("jobPostingInfo") or {}
        except Exception:
            return
        desc = with_requirements(info.get("jobDescription"), 1800)
        if desc:
            extra = ". ".join(p for p in (info.get("timeType"), info.get("remoteType")) if p)
            item.description = (f"{extra}. " if extra else "") + desc
            amount, currency, text = parse_any_amount(desc)
            if amount:
                item.valuation_amount, item.valuation_currency, item.raw_reward_text = amount, currency, text
        if info.get("location"):
            item.location = info["location"]
        if info.get("remoteType"):
            item.work_mode = work_mode_from(info.get("remoteType")) or item.work_mode
        if info.get("externalUrl"):
            item.source_url = info["externalUrl"]
