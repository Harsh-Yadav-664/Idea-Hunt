"""Opire source (Wave 9) — paid GitHub issue bounties, keyless JSON (`api.opire.dev/rewards`).

Each reward is a funded GitHub issue: pick it, open a PR, get paid. The canonical URL IS the GitHub
issue, so the same bounty found by the GitHub/Algora sources merges into one row (dedup). The amount is
an earnable reward (structured → reward_rank 2). Opire's `pendingPrice` units are unreliable on some rows,
so an amount is taken from a "[$500]"-style title first, then pendingPrice, and dropped if implausible.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator

from ..canonical import normalize_canonical_url
from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from .base import Source

_API = "https://api.opire.dev/rewards"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
       "Accept": "application/json"}
_TITLE_AMT_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*\$")
_MAX_PLAUSIBLE_USD = 50_000
_MAX_AGE_DAYS = 120


def _amount(raw: dict) -> float | None:
    m = _TITLE_AMT_RE.search(raw.get("title") or "")
    if m:
        try:
            return float((m.group(1) or m.group(2)).replace(",", ""))
        except ValueError:
            pass
    pp = raw.get("pendingPrice") or {}
    if pp.get("unit") == "USD_CENT" and pp.get("value"):
        usd = pp["value"] / 100.0
        if 1 <= usd <= _MAX_PLAUSIBLE_USD:
            return round(usd, 2)
    return None


def to_item(raw: dict, now: float | None = None) -> RawItem | None:
    if not isinstance(raw, dict) or not raw.get("title") or not raw.get("url"):
        return None
    if re.match(r"\s*(🎯|\[test\]|test\b)", raw["title"], re.I):  # farmed / test bounties
        return None
    amount = _amount(raw)
    if amount is None or amount < settings.opire_min_usd or amount > _MAX_PLAUSIBLE_USD:
        return None
    created = (raw.get("createdAt") or 0) / 1000.0
    now = now if now is not None else time.time()
    if created and (now - created) > _MAX_AGE_DAYS * 86400:
        return None
    url = normalize_canonical_url(raw["url"])
    org = (raw.get("organization") or {}).get("name") or ""
    proj = (raw.get("project") or {}).get("name") or ""
    langs = [l for l in (raw.get("programmingLanguages") or []) if isinstance(l, str)]
    trying = len(raw.get("tryingUsers") or [])
    desc = (f"Paid GitHub bounty on {org}/{proj}. {trying} people already trying it. "
            + (f"Languages: {', '.join(langs)}. " if langs else "")
            + "Open the issue, submit a PR, get paid through Opire.")
    return RawItem(
        source_name="opire", source_url=raw["url"], canonical_url=url,
        title=re.sub(r"^\s*\[bounty\]\s*", "", raw["title"], flags=re.I).strip(),
        default_category="opensource", description=desc, raw_tags=["bounty"] + langs[:4],
        raw_reward_text=f"${amount:,.0f}", reward_amount=amount, reward_currency="USD", reward_rank=2,
        posted_date=time.strftime("%Y-%m-%d", time.gmtime(created)) if created else None,
    )


class OpireSource(Source):
    name = "opire"
    default_category = "opensource"
    section = "ideas"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None
        self._repo_cache: dict[str, bool] = {}

    def _repo_ok(self, project_url: str | None) -> bool:
        """Opire has bounty-farming spam: forks of famous repos under throwaway accounts with inflated
        bounties. Trust only real repos — not a fork, not archived, at least OPIRE_MIN_STARS stars
        (one cached GitHub lookup per repo). Fails CLOSED: a lookup error drops the item."""
        m = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", project_url or "")
        if not m:
            return False
        api = f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}"
        if api in self._repo_cache:
            return self._repo_cache[api]
        headers = {"Accept": "application/vnd.github+json"}
        if settings.github_token:
            headers["Authorization"] = f"Bearer {settings.github_token}"
        try:
            repo = self._client.get_json(api, headers=headers)
            ok = (not repo.get("fork") and not repo.get("archived")
                  and int(repo.get("stargazers_count") or 0) >= settings.opire_min_stars)
        except Exception:
            ok = False
        self._repo_cache[api] = ok
        return ok

    def fetch(self) -> Iterator[RawItem]:
        if not settings.opire_enabled:
            return
        seen: set[str] = set()
        try:
            for page in range(1, settings.opire_max_pages + 1):
                try:
                    rows = self._client.get_json(_API, headers=_UA, params={"limit": 30, "page": page})
                except Exception as exc:
                    print(f"[scrape] source={self.name}: page {page} skipped ({type(exc).__name__}: {exc})")
                    break
                if not isinstance(rows, list) or not rows:
                    break
                for raw in rows:
                    item = to_item(raw)
                    if not item or item.canonical_url in seen:
                        continue
                    if not (raw.get("featuredBy") or self._repo_ok((raw.get("project") or {}).get("url"))):
                        continue
                    seen.add(item.canonical_url)
                    yield item
        finally:
            if self._owns_client:
                self._client.close()
