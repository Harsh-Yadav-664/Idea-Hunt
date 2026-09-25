"""Algora OSS-bounty source (Wave 3) — real, paid, open-source bounties.

Algora has **no global feed or search JSON** (validated live during planning, §20), so
this source is deliberately *curated and lean*: for each org slug in `ALGORA_ORGS` it

  1. hits the keyless shields badge endpoint
     `https://algora.io/api/shields/{org}/bounties?status=open` — a one-request cheap gate
     that reports the org's total open bounty value; orgs sitting at `$0` (or an
     unreadable badge) are skipped without ever fetching their board, and
  2. for the rest, pulls the server-rendered board HTML
     `https://algora.io/{org}/bounties?status=open` and extracts each **GitHub issue URL**
     paired with its nearest dollar amount.

An Algora bounty is a **structured earnable reward** (`reward_rank=2`, USD) — it outranks
a title-parsed amount on a merge, and because the canonical identity is the GitHub issue
URL, a bounty also surfaced by the GitHub source dedups into one item with Algora's
verified price winning. Amounts below `ALGORA_MIN_USD` are dropped (the board is currently
sparse and full of $1–$10 micro-bounties). Everything fails soft **per org**: a wrong slug,
a 404, or a layout change yields nothing for that org and never aborts the scan — so this
brittle-by-nature scrape can't produce dead links or kill the run. It's easy to disable by
emptying `ALGORA_ORGS`.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from .base import Source

SHIELDS_URL = "https://algora.io/api/shields/{org}/bounties"
BOARD_URL = "https://algora.io/{org}/bounties"
REWARD_RANK = 2   # structured, verified bounty > a title-parsed reward (rank 1)

_ISSUE_RE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/issues/\d+")
_AMOUNT_RE = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)")
_SLUG_RE = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)")
_NEAR_CHARS = 600   # an amount this close to an issue URL in the HTML is that issue's bounty


class AlgoraSource(Source):
    name = "algora"
    default_category = "opensource"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()
        try:
            for org in settings.algora_orgs:
                try:
                    yield from self._fetch_org(org, seen)
                except Exception as exc:  # fail soft per org — never abort the whole scan
                    print(f"[scrape] source={self.name}: org={org} skipped ({type(exc).__name__}: {exc})")
                    continue
        finally:
            if self._owns_client:
                self._client.close()

    def _fetch_org(self, org: str, seen: set[str]) -> Iterator[RawItem]:
        # Cheap gate: skip orgs whose badge reports no open bounty value.
        if not self._org_has_value(org):
            return
        board = self._client.get_text(BOARD_URL.format(org=org), params={"status": "open"})
        if not board:
            return
        bounties = _extract_bounties(board)
        titles = _extract_titles(board)
        kept = 0
        # Best-first within the org so the per-org cap keeps the biggest bounties.
        for url, amount in sorted(bounties.items(), key=lambda kv: kv[1], reverse=True):
            if kept >= settings.algora_max_per_org:
                break
            if amount < settings.algora_min_usd or url in seen:
                continue
            seen.add(url)
            kept += 1
            m = _SLUG_RE.search(url)
            where = f"{m.group(1)}/{m.group(2)}#{m.group(3)}" if m else org
            issue_title = titles.get(url)
            yield RawItem(
                source_name=self.name,
                source_url=url,
                canonical_url=url,
                title=f"{issue_title} ({where})" if issue_title else _title_for(url),
                description=(f"Algora bounty: ${amount:,.0f} on {where}. Solve the GitHub issue, open a PR, "
                             f"get paid through Algora. {issue_title or ''}"),
                default_category=self.default_category,
                raw_tags=["algora", org, "bounty"],
                raw_reward_text=f"${amount:,.0f}",
                reward_amount=amount,
                reward_currency="USD",
                reward_rank=REWARD_RANK,
            )

    def _org_has_value(self, org: str) -> bool:
        """True if the org's shields badge reports a readable, non-zero open bounty total."""
        data = self._client.get_json(SHIELDS_URL.format(org=org), params={"status": "open"})
        message = data.get("message") if isinstance(data, dict) else None
        if not message:
            return False
        m = _AMOUNT_RE.search(message)
        return bool(m and _to_amount(m.group(1)))


def _extract_bounties(html_text: str) -> dict[str, float]:
    """Map each GitHub issue URL in the board HTML to its nearest dollar amount, keeping the
    largest amount seen if a URL appears more than once."""
    amounts: list[tuple[int, float]] = []
    for m in _AMOUNT_RE.finditer(html_text):
        amt = _to_amount(m.group(1))
        if amt is not None:
            amounts.append((m.start(), amt))

    best: dict[str, float] = {}
    for m in _ISSUE_RE.finditer(html_text):
        url, upos = m.group(0), m.start()
        near = sorted(
            ((abs(apos - upos), amt) for apos, amt in amounts if abs(apos - upos) <= _NEAR_CHARS),
            key=lambda x: x[0],
        )
        if not near:
            continue
        amount = near[0][1]  # nearest amount to this issue link
        if url not in best or amount > best[url]:
            best[url] = amount
    return best


_ANCHOR_RE = re.compile(r'<a href="(https://github\.com/[\w.-]+/[\w.-]+/issues/\d+)"[^>]*>(.*?)</a>', re.S)
_TAGS_RE = re.compile(r"<[^>]+>")


def _extract_titles(html_text: str) -> dict[str, str]:
    """Issue URL → issue title, read from the board's issue anchor (its last text part is the title;
    the first is the 'repo#number' label)."""
    out: dict[str, str] = {}
    for m in _ANCHOR_RE.finditer(html_text):
        parts = [p.strip() for p in _TAGS_RE.split(m.group(2)) if p.strip()]
        parts = [html.unescape(p) for p in parts if not re.fullmatch(r"[\w.-]+#\d+", p)]
        if parts and m.group(1) not in out:
            out[m.group(1)] = parts[-1][:160]
    return out


def _title_for(url: str) -> str:
    m = _SLUG_RE.search(url)
    if not m:
        return url
    owner, repo, number = m.groups()
    return f"{owner}/{repo} — bounty on issue #{number}"


def _to_amount(raw: str) -> float | None:
    try:
        amount = float(raw.replace(",", ""))
    except ValueError:
        return None
    return amount if amount > 0 else None
