"""GitHub Search API source (Phase 1, Wave-3 hardened).

Searches public issues by label (`bounty`, `help wanted`, …), one query per label,
and yields them as RawItems.

Money model (Wave 3): an amount is trusted as an **earnable** bounty only when it's
encoded in a *label* (`reward-100-usd`, `💎 $250`) — an intentional, structured signal.
An amount in the free-text *title* is treated as market evidence → `valuation` (grey),
and the Phase-8 AI decides earnable-vs-valuation later. This kills the false-green
"$100 to build X" title bounties before any model runs.

Quality gate (Wave 3): with `GITHUB_MIN_STARS > 0`, issues from archived or low-star
repos are dropped — one cached repo lookup per repo — to cut the "fakish" label-search
noise now that Algora provides verified bounties.

Category is left at the source default (`opensource`); the reward-first override that
promotes bounty issues to `paid-bounty` is Phase 4 (§9). `canonical_url` is the issue's
`html_url`, which already equals §8's constructed form for GitHub issues.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount, parse_reward
from .base import Source

SEARCH_URL = "https://api.github.com/search/issues"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description


class GitHubSource(Source):
    name = "github"
    default_category = "opensource"

    def __init__(self, client: RateLimitedClient | None = None):
        # Own the client if none is injected, so we can close it after fetching.
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None
        self._repo_cache: dict[str, bool] = {}  # repository_url → passes the quality gate

    def _headers(self) -> dict:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if settings.github_token:
            headers["Authorization"] = f"Bearer {settings.github_token}"
        return headers

    def fetch(self) -> Iterator[RawItem]:
        yield from drop_bounty_farms(list(self._fetch_all()))

    def _fetch_all(self) -> Iterator[RawItem]:
        seen: set[str] = set()  # avoid yielding the same issue twice across label queries
        try:
            for label in settings.github_labels:
                query = f'label:"{label}" state:open type:issue'
                data = self._client.get_json(
                    SEARCH_URL,
                    headers=self._headers(),
                    params={
                        "q": query,
                        "per_page": min(settings.github_max_per_label, 100),
                        "sort": "created",
                        "order": "desc",
                    },
                )
                for raw in data.get("items", []):
                    if "pull_request" in raw:  # search returns PRs too; we only want issues
                        continue
                    # Skip issues already assigned to someone — they're claimed, not open to new builders.
                    if raw.get("assignee") is not None:
                        continue
                    # Skip self-labeled WIP issues (common GitHub convention for claimed work).
                    title_lower = (raw.get("title") or "").lower()
                    if any(w in title_lower for w in ("[wip]", "wip:", "in progress", "[claimed]", "[taken]")):
                        continue
                    url = raw.get("html_url")
                    if not url or url in seen:
                        continue
                    labels_l = " ".join(l.get("name", "") for l in raw.get("labels", [])).lower()
                    body_l = (raw.get("body") or "")[:600].lower()
                    # Already paid out, or a re-listing by a bounty-aggregator repo (not the real one).
                    if any(w in labels_l for w in ("rewarded", "💰", "paid out", "completed")):
                        continue
                    if "原始链接" in body_l or "source url" in body_l or "original link" in body_l:
                        continue
                    repo_slug = "/".join((raw.get("repository_url") or "").split("/")[-2:]).lower()
                    if repo_slug in {r.lower() for r in settings.github_bounty_deny_repos}:
                        continue
                    item = self._to_item(raw)
                    # Wave 10 legitimacy: a "bounty" with no amount anywhere is not a paid task, and a
                    # bounty on a fork / throwaway / tiny repo is almost always bounty-farming spam.
                    if item.reward_amount is None and item.valuation_amount is None:
                        continue
                    min_stars = max(settings.github_min_stars, settings.github_bounty_min_stars)
                    if min_stars > 0 and not self._repo_ok(raw.get("repository_url"), min_stars):
                        continue
                    seen.add(url)
                    yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _repo_ok(self, repo_url: str | None, min_stars: int | None = None) -> bool:
        """Keep only bounties from a real repo: not a fork, not archived, >= min_stars stars.
        One cached GET per repo. Fails CLOSED: an unverifiable bounty is not shown (fake bounties
        are worse than a missing one)."""
        if not repo_url:
            return False
        if repo_url in self._repo_cache:
            return self._repo_cache[repo_url]
        need = settings.github_min_stars if min_stars is None else min_stars
        try:
            repo = self._client.get_json(repo_url, headers=self._headers())
            ok = (not repo.get("archived", False) and not repo.get("fork", False)
                  and int(repo.get("stargazers_count", 0)) >= need)
        except Exception:  # noqa: BLE001
            ok = False
        self._repo_cache[repo_url] = ok
        return ok

    def _to_item(self, raw: dict) -> RawItem:
        title = (raw.get("title") or "").strip()
        labels = [lbl.get("name", "") for lbl in raw.get("labels", []) if lbl.get("name")]

        body = raw.get("body") or None
        if body:
            body = body[:DESCRIPTION_MAX]

        url = raw["html_url"]

        # Trust an amount as an earnable bounty only when a *label* carries it (structured,
        # intentional signal — `reward-100-usd`, `💎 $250`). A title amount is market evidence,
        # so it seeds valuation (grey) and the AI reclassifies earnable-vs-valuation later.
        reward_amount = reward_currency = None
        valuation_amount = valuation_currency = None
        amount, currency, reward_text = parse_reward(*labels)
        if amount is not None:
            reward_amount, reward_currency = amount, currency
        else:
            valuation_amount, valuation_currency, reward_text = parse_any_amount(title)

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=labels,
            raw_reward_text=reward_text,
            reward_amount=reward_amount,
            reward_currency=reward_currency,
            valuation_amount=valuation_amount,
            valuation_currency=valuation_currency,
            # A label-encoded bounty is a structured signal (rank 2 — wins a cross-source merge
            # over a title parse); with no such label there's no earnable reward (rank 0) and any
            # title amount sits in valuation instead.
            reward_rank=2 if reward_amount is not None else 0,
            posted_date=raw.get("created_at"),
        )


def drop_bounty_farms(items: list[RawItem], max_same: int = 3) -> list[RawItem]:
    """Bounty farms mass-produce templated issues with one identical bounty (e.g. seven "$780 — endpoint
    missing auth middleware (reissue)" issues in one repo). A real project rarely posts more than a
    couple of same-amount bounties at once, so a repo with more than `max_same` issues at the same
    amount in one scan is dropped entirely."""
    from collections import Counter

    def key(it: RawItem) -> tuple[str, float | None]:
        repo = "/".join(it.canonical_url.split("/")[3:5]).lower()
        return repo, it.reward_amount if it.reward_amount is not None else it.valuation_amount

    counts = Counter(key(it) for it in items)
    farms = {repo for (repo, amount), n in counts.items() if n > max_same}
    if farms:
        print(f"[scrape] source=github: dropped bounty farm repo(s): {', '.join(sorted(farms))}")
    return [it for it in items if key(it)[0] not in farms]
