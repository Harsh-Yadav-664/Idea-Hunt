"""Remote-job boards (Wave 10) — Jobicy (API), We Work Remotely (RSS), Working Nomads (API). Keyless.

Remote roles are only useful to an India-based new grad when they are open worldwide / to APAC / India;
"Remote — US only" is effectively a foreign onsite role. So each board's region field is read and the
role is kept only when it is worldwide or includes India/APAC. Senior roles are dropped by the shared
picker. Every link is the board's own posting page (it redirects to the employer's apply page).
"""

from __future__ import annotations

import html as htmllib
import re
from collections.abc import Iterator
from email.utils import parsedate_to_datetime

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobpick import pick
from ._jobutil import norm_date, strip_html
from .base import Source

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
_OPEN_REGION_RE = re.compile(r"anywhere|worldwide|global|world|international|apac|asia|india|emea|remote$",
                             re.IGNORECASE)
_CLOSED_REGION_RE = re.compile(r"\b(us|usa|united states|u\.s\.|north america|canada|uk only|europe only|"
                               r"eu only|latam|americas)\b(?! or)", re.IGNORECASE)


def region_ok(region: str | None) -> bool:
    """True when a remote role is workable from India (worldwide / APAC / India / unspecified)."""
    r = (region or "").strip()
    if not r:
        return True
    if re.search(r"india|apac|asia|anywhere|worldwide|global", r, re.IGNORECASE):
        return True
    return not _CLOSED_REGION_RE.search(r) and bool(_OPEN_REGION_RE.search(r))


def _item(source: str, url: str, title: str, company: str | None, region: str | None, desc: str | None,
          posted: str | None, comp: str | None = None, tags: list[str] | None = None) -> RawItem | None:
    if not url or not title or not region_ok(region):
        return None
    amount, currency, text = parse_any_amount(comp or "")
    where = f"Remote ({region})" if region else "Remote"
    return RawItem(
        source_name=source, source_url=url, canonical_url=url, title=title.strip(),
        default_category="company-job", section="jobs",
        description=(f"Remote, open to: {region or 'anywhere'}. " + (desc or ""))[:1800],
        company=company, location=where, work_mode="remote", posted_date=posted,
        valuation_amount=amount, valuation_currency=currency, raw_reward_text=text, reward_rank=0,
        raw_tags=[t for t in (tags or []) if t],
    )


class JobicySource(Source):
    """jobicy.com/api/v2/remote-jobs — keyless JSON of remote roles with a `jobGeo` region."""

    name = "jobicy"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.remote_boards_enabled:
            return
        pool: dict[str, RawItem] = {}
        try:
            for tag in settings.jobicy_tags:
                try:
                    data = self._client.get_json("https://jobicy.com/api/v2/remote-jobs", headers=_UA,
                                                 params={"count": 50, "tag": tag})
                except Exception as exc:
                    print(f"[scrape] source={self.name}: tag {tag!r} skipped ({type(exc).__name__}: {exc})")
                    continue
                for j in (data or {}).get("jobs") or []:
                    comp = (f"{j.get('salaryCurrency') or ''} {j.get('annualSalaryMin') or ''}"
                            if j.get("annualSalaryMin") else "")
                    it = _item(self.name, j.get("url") or "", htmllib.unescape(j.get("jobTitle") or ""),
                               j.get("companyName"), j.get("jobGeo"),
                               strip_html(j.get("jobExcerpt") or j.get("jobDescription"), 1400),
                               norm_date(j.get("pubDate")), comp, [j.get("jobLevel") or ""])
                    if it and it.canonical_url not in pool:
                        pool[it.canonical_url] = it
        finally:
            if self._owns_client:
                self._client.close()
        yield from pick(list(pool.values()), settings.remote_board_max_items)


class WeWorkRemotelySource(Source):
    """weworkremotely.com category RSS — title is "Company: Role", region is in <region>."""

    name = "weworkremotely"
    default_category = "company-job"
    section = "jobs"
    _FEEDS = ("https://weworkremotely.com/categories/remote-programming-jobs.rss",
              "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
              "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss")
    _ITEM_RE = re.compile(r"<item>(.*?)</item>", re.S)

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    @staticmethod
    def _tag(block: str, name: str) -> str:
        m = re.search(rf"<{name}>(.*?)</{name}>", block, re.S)
        if not m:
            return ""
        return htmllib.unescape(re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(1).strip()))

    def parse(self, xml: str) -> list[RawItem]:
        out = []
        for block in self._ITEM_RE.findall(xml):
            raw_title = self._tag(block, "title")
            company, _, role = raw_title.partition(":")
            try:
                posted = parsedate_to_datetime(self._tag(block, "pubDate")).date().isoformat()
            except (TypeError, ValueError):
                posted = None
            it = _item(self.name, self._tag(block, "link") or self._tag(block, "guid"),
                       (role or raw_title).strip(), company.strip() if role else None,
                       self._tag(block, "region"), strip_html(self._tag(block, "description"), 1400), posted)
            if it:
                out.append(it)
        return out

    def fetch(self) -> Iterator[RawItem]:
        if not settings.remote_boards_enabled:
            return
        pool: dict[str, RawItem] = {}
        try:
            for feed in self._FEEDS:
                try:
                    xml = self._client.get_text(feed, headers=_UA)
                except Exception as exc:
                    print(f"[scrape] source={self.name}: feed skipped ({type(exc).__name__}: {exc})")
                    continue
                for it in self.parse(xml):
                    pool.setdefault(it.canonical_url, it)
        finally:
            if self._owns_client:
                self._client.close()
        yield from pick(list(pool.values()), settings.remote_board_max_items)


class WorkingNomadsSource(Source):
    """workingnomads.com/api/exposed_jobs/ — keyless JSON; keeps development roles open worldwide."""

    name = "workingnomads"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.remote_boards_enabled:
            return
        try:
            rows = self._client.get_json("https://www.workingnomads.com/api/exposed_jobs/", headers=_UA)
        except Exception as exc:
            print(f"[scrape] source={self.name}: skipped ({type(exc).__name__}: {exc})")
            return
        finally:
            if self._owns_client:
                self._client.close()
        pool = []
        for j in rows if isinstance(rows, list) else []:
            if not re.search(r"develop|engineer|data|machine|software|ai\b", f"{j.get('category_name')} {j.get('title')}", re.I):
                continue
            it = _item(self.name, j.get("url") or "", j.get("title") or "", j.get("company_name"),
                       j.get("location"), strip_html(j.get("description"), 1400), norm_date(j.get("pub_date")),
                       tags=[t.strip() for t in (j.get("tags") or "").split(",")][:6])
            if it:
                pool.append(it)
        yield from pick(pool, settings.remote_board_max_items)
