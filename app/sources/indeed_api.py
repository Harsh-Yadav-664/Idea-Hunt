"""Indeed India (Wave 10) — Indeed's mobile-app GraphQL job search, keyless, no browser.

Same approach as the open-source JobSpy scraper (MIT): the Indeed iOS app queries
`https://apis.indeed.com/graphql` with a public app key, which returns clean structured jobs (title,
employer + size, city, posting time, salary when listed, attribute tags such as "Fresher" /
"Internship" / "Full-time") without the Cloudflare wall of the website. Country is India (indeed-co: IN).
Only postings from the last INDEED_MAX_DAYS days are requested. Fails soft per query.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobpick import pick
from ._jobutil import strip_html, with_requirements, work_mode_from
from .base import Source

_API = "https://apis.indeed.com/graphql"
_HEADERS = {
    "content-type": "application/json",
    "indeed-api-key": "161092c2017b5bbab13edb12461a62d5a833871e7cad6d9d475304573de67ac8",
    "accept": "application/json", "indeed-locale": "en-US", "accept-language": "en-US,en;q=0.9",
    "user-agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) AppleWebKit/605.1.15 "
                   "(KHTML, like Gecko) Mobile/15E148 Indeed App 193.1"),
    "indeed-app-info": "appv=193.1; appid=com.indeed.jobsearch; osv=16.6.1; os=ios; dtype=phone",
    "indeed-co": "IN",
}
_QUERY = """query GetJobData {
  jobSearch(what: %s location: {where: %s, radius: 100, radiusUnit: MILES} limit: 50 sort: DATE
            filters: {date: {field: "dateOnIndeed", start: "%dd"}}) {
    results { job {
      key title datePublished
      description { html }
      location { city formatted { long } }
      compensation { baseSalary { unitOfWork range { ... on Range { min max } } } currencyCode
                     estimated { currencyCode baseSalary { unitOfWork range { ... on Range { min max } } } } }
      attributes { label }
      employer { name dossier { employerDetails { employeesLocalizedLabel } } }
      recruit { viewJobUrl }
    } }
  }
}"""
_UNIT = {"YEAR": "year", "MONTH": "month", "WEEK": "week", "DAY": "day", "HOUR": "hour"}


def to_item(job: dict) -> RawItem | None:
    """One GraphQL `job` object → RawItem (pure; unit-tested)."""
    if not isinstance(job, dict) or not job.get("key") or not job.get("title"):
        return None
    url = f"https://in.indeed.com/viewjob?jk={job['key']}"
    emp = job.get("employer") or {}
    size = (((emp.get("dossier") or {}).get("employerDetails")) or {}).get("employeesLocalizedLabel")
    attrs = [a.get("label") for a in (job.get("attributes") or []) if isinstance(a, dict) and a.get("label")]
    loc = (((job.get("location") or {}).get("formatted")) or {}).get("long") or "India"
    comp = job.get("compensation") or {}
    base = comp.get("baseSalary") or ((comp.get("estimated") or {}).get("baseSalary")) or {}
    rng = base.get("range") or {}
    cur = comp.get("currencyCode") or (comp.get("estimated") or {}).get("currencyCode") or "INR"
    lo, hi = rng.get("min"), rng.get("max")
    amount = ((lo + hi) / 2 if lo and hi else lo or hi) or None
    unit = _UNIT.get((base.get("unitOfWork") or "").upper())
    body = with_requirements((job.get("description") or {}).get("html"), 1500) or ""
    facts = []
    if attrs:
        facts.append("Tags: " + ", ".join(dict.fromkeys(attrs)))
    if size:
        facts.append(f"Company size: {size} employees")
    if amount:
        facts.append(f"Pay {cur} {amount:,.0f}" + (f" per {unit}" if unit else ""))
    posted = job.get("datePublished")
    posted_iso = (datetime.fromtimestamp(posted / 1000, tz=timezone.utc).date().isoformat()
                  if isinstance(posted, (int, float)) and posted > 0 else None)
    return RawItem(
        source_name="indeed", source_url=url, canonical_url=url, title=job["title"].strip(),
        default_category="company-job", section="jobs",
        description=(". ".join(facts) + ". " + body)[:1800] if facts else body[:1800],
        raw_tags=attrs[:8], valuation_amount=float(amount) if amount else None,
        valuation_currency=cur if amount else None, reward_rank=0,
        company=emp.get("name"), location=loc,
        work_mode=work_mode_from(loc, " ".join(attrs), job["title"]) or "onsite", posted_date=posted_iso,
    )


class IndeedAPISource(Source):
    name = "indeed"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.indeed_enabled:
            return
        from ._jobutil import job_queries

        pool: dict[str, RawItem] = {}
        try:
            for q in job_queries(settings.indeed_queries):
                query = _QUERY % (_gql_str(q), _gql_str(settings.indeed_location), settings.indeed_max_days)
                try:
                    data = self._client.post_json(_API, json={"query": query}, headers=_HEADERS)
                except Exception as exc:
                    print(f"[scrape] source={self.name}: query {q!r} skipped ({type(exc).__name__}: {exc})")
                    continue
                results = (((data or {}).get("data") or {}).get("jobSearch") or {}).get("results") or []
                for r in results:
                    item = to_item(r.get("job") or {})
                    if item and item.canonical_url not in pool:
                        pool[item.canonical_url] = item
        finally:
            if self._owns_client:
                self._client.close()
        yield from pick(list(pool.values()), settings.indeed_max_items)


def _gql_str(s: str) -> str:
    return '"' + (s or "").replace("\\", " ").replace('"', " ") + '"'
