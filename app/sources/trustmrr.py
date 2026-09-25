"""TrustMRR source (Wave 10) — real products with VERIFIED revenue (Stripe/LemonSqueezy-connected).

Proven-product evidence for the Ideas feed: "this AI tool earns $5.8k/mo; the owner is selling it for
$27.5k". That is exactly the valuation reference the owner wants (what kind of software earns money, and
what it's worth), not an earnable reward. Two keyless pages are read: /acquire (products for sale, with
asking price) and the home leaderboard (top verified revenue). Data is embedded in the Next.js RSC
payload as `initialStartups`; we decode the payload strings and pull those arrays. Fails soft.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import norm_date
from .base import Source

_BASE = "https://trustmrr.com"
_PAGES = ("/acquire", "/")
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/126.0 Safari/537.36"}
_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')
_AI_CATS = re.compile(r"artificial intelligence|\bai\b|developer|saas|productivity|automation|marketing|"
                      r"analytics|no[- ]?code|data|education|content", re.IGNORECASE)


def _payload(page_html: str) -> str:
    """Concatenate every decoded RSC chunk (each is a JSON string literal)."""
    out = []
    for m in _PUSH_RE.finditer(page_html):
        try:
            out.append(json.loads(f'"{m.group(1)}"'))
        except ValueError:
            continue
    return "".join(out)


def _arrays(text: str, key: str) -> list[list]:
    """Every JSON array that follows `"key":` in text (bracket-matched, string-aware)."""
    found = []
    needle = f'"{key}":['
    start = text.find(needle)
    while start != -1:
        i = start + len(needle) - 1
        depth, in_str, esc = 0, False, False
        for j in range(i, len(text)):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    try:
                        found.append(json.loads(text[i:j + 1]))
                    except ValueError:
                        pass
                    break
        start = text.find(needle, start + 1)
    return found


def parse_startups(page_html: str) -> list[dict]:
    text = _payload(page_html) or page_html
    out: list[dict] = []
    for arr in _arrays(text, "initialStartups") + _arrays(text, "startups"):
        out.extend(x for x in arr if isinstance(x, dict) and x.get("slug"))
    return out


def to_item(s: dict) -> RawItem | None:
    """One TrustMRR startup dict → RawItem, or None (pure; unit-tested)."""
    if s.get("stealthMode") or not s.get("name") or not s.get("slug"):
        return None
    rev = float(s.get("currentLast30DaysRevenue") or 0)
    if rev < settings.trustmrr_min_monthly_usd:
        return None
    cat = s.get("userCategory") or ""
    ask = s.get("askingPrice")
    growth = s.get("growth30d")
    margin = s.get("profitMarginLast30Days")
    desc = (s.get("description") or "").strip()
    facts = [f"Verified revenue ${rev:,.0f}/month (last 30 days)"]
    if growth is not None:
        facts.append(f"growth {float(growth):+.0f}% in 30 days")  # TrustMRR reports percent already
    if margin is not None:
        facts.append(f"profit margin {margin:.0f}%")
    if ask:
        facts.append(f"for sale: asking ${float(ask):,.0f}")
    if cat:
        facts.append(f"category: {cat}")
    title = f"{s['name']}: {desc.split('.')[0][:90]}" if desc else s["name"]
    valuation = float(ask) if ask else round(rev * 12, 2)
    return RawItem(
        source_name="trustmrr", source_url=f"{_BASE}/startup/{s['slug']}",
        canonical_url=f"{_BASE}/startup/{s['slug']}", title=title,
        default_category="showcase", description=(". ".join(facts) + ". " + desc)[:1900],
        raw_tags=[t for t in ("revenue-verified", "for-sale" if ask else "", cat) if t],
        raw_reward_text=f"${rev:,.0f}/mo", valuation_amount=valuation, valuation_currency="USD",
        reward_rank=0, posted_date=norm_date(s.get("firstListedForSaleAt") or s.get("createdAt")),
    )


class TrustMRRSource(Source):
    name = "trustmrr"
    default_category = "showcase"
    section = "ideas"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.trustmrr_enabled:
            return
        pool: dict[str, RawItem] = {}
        try:
            for path in _PAGES:
                try:
                    page = self._client.get_text(_BASE + path, headers=_UA)
                except Exception as exc:
                    print(f"[scrape] source={self.name}: {path} skipped ({type(exc).__name__}: {exc})")
                    continue
                for s in parse_startups(page):
                    item = to_item(s)
                    if item and item.canonical_url not in pool:
                        pool[item.canonical_url] = item
        finally:
            if self._owns_client:
                self._client.close()
        # AI/software categories first, then by revenue — the owner builds AI/ML software.
        ranked = sorted(pool.values(), key=lambda it: (
            0 if _AI_CATS.search(" ".join(it.raw_tags)) else 1, -(it.valuation_amount or 0)))
        yield from ranked[: settings.trustmrr_max_items]
