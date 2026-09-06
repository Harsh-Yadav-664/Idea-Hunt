"""Wave 3 source-parser + money-routing tests — fully offline, no network.

Each source takes an injected client at construction (the same seam currency.py uses), so
these drive the real fetch/parse path against fixture strings and a fake HTTP client. The
one behaviour they all pin down is the Wave-3 money model at the *source* layer:

  * STRUCTURED earnable prizes/bounties (Devpost prize pool, Algora bounty, a GitHub bounty
    *label*) → green `reward_amount` with `reward_rank=2`.
  * FREE-TEXT amounts (a Reddit body "$300", a GitHub *title* "$500") → grey `valuation_amount`,
    `reward_rank=0` — the AI reclassifies later. This is the fix for the false-green "$100"
    that motivated the whole wave.
  * ProductHunt carries NO money at all — pure market evidence.

`settings` is a frozen dataclass, so per-source knobs are overridden by rebinding the module's
`settings` name to a SimpleNamespace (auto-reverted by monkeypatch), never by mutating it.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx

from app.sources.algora import AlgoraSource, _extract_bounties, _title_for
from app.sources.devpost import DevpostSource, _parse_prize
from app.sources.github import GitHubSource
from app.sources.producthunt import ProductHuntSource
from app.sources.reddit import RedditSource


class FakeClient:
    """Stands in for RateLimitedClient: serves canned JSON/text by URL-substring match.
    Records the URLs it was asked for so a test can assert what was (and wasn't) fetched."""

    def __init__(self, json_by_key: dict | None = None, text_by_key: dict | None = None):
        self._json = json_by_key or {}
        self._text = text_by_key or {}
        self.json_calls: list[str] = []
        self.text_calls: list[str] = []

    @staticmethod
    def _match(url: str, table: dict, default):
        for key, val in table.items():
            if key in url:
                return val
        return default

    def get_json(self, url, **_kw):
        self.json_calls.append(url)
        return self._match(url, self._json, {})

    def get_text(self, url, **_kw):
        self.text_calls.append(url)
        return self._match(url, self._text, "")

    def close(self):
        pass


# ── Devpost: HTML prize-span unwrap → earnable competition reward ──────────────────────

def test_devpost_parse_prize_unwraps_html_span():
    assert _parse_prize("<span data-currency-value>25,000</span> <span>in prizes</span>") == 25000.0
    assert _parse_prize("&lt;span data-currency-value&gt;10,000&lt;/span&gt;") == 10000.0  # escaped
    assert _parse_prize("<span>Knowledge</span>") is None   # no data-currency-value marker
    assert _parse_prize("<span data-currency-value>0</span>") is None  # zero is not a prize
    assert _parse_prize("") is None
    assert _parse_prize(None) is None


DEVPOST_JSON = {"hackathons": [
    {"title": "AI Agents Hackathon", "url": "https://devpost.com/aihack",
     "organization_name": "DevCo", "themes": [{"name": "Machine Learning"}, {"name": "AI"}],
     "tagline": "Build autonomous agents",
     "prize_amount": "<span data-currency-value>25,000</span> <span>in prizes</span>",
     "submission_period_dates": "Aug 20 - Sep 15, 2026"},
    {"title": "Docs Sprint", "url": "https://devpost.com/docs", "organization_name": "OSSF",
     "themes": [], "tagline": "Improve docs", "prize_amount": "",
     "submission_period_dates": "Sep 2026"},
]}


def test_devpost_fetch_routes_prize_as_earnable(monkeypatch):
    monkeypatch.setattr("app.sources.devpost.settings", SimpleNamespace(devpost_max_pages=1))
    src = DevpostSource(client=FakeClient(json_by_key={"devpost.com/api/hackathons": DEVPOST_JSON}))
    items = {it.title: it for it in src.fetch()}
    assert set(items) == {"AI Agents Hackathon", "Docs Sprint"}

    prized = items["AI Agents Hackathon"]
    assert prized.reward_amount == 25000.0 and prized.reward_currency == "USD"
    assert prized.reward_rank == 2 and prized.default_category == "competition"
    assert "DevCo" in prized.raw_tags and "Machine Learning" in prized.raw_tags

    free = items["Docs Sprint"]  # no cash prize → stays a plain competition, no green reward
    assert free.reward_amount is None and free.reward_rank == 0


# ── Algora: board-HTML issue↔amount extraction → earnable bounty, gated + floored ──────

ALGORA_BOARD = (
    '<a href="https://github.com/calcom/cal.com/issues/123">Fix scheduling</a> &nbsp; $150'
    + " " * 150
    + '$30 <a href="https://github.com/calcom/cal.com/issues/456">Improve API</a>'
    + " " * 150
    + '<a href="https://github.com/calcom/cal.com/issues/789">Tiny typo</a> $10'
)


def test_algora_extract_bounties_maps_each_issue_to_nearest_amount():
    assert _extract_bounties(ALGORA_BOARD) == {
        "https://github.com/calcom/cal.com/issues/123": 150.0,
        "https://github.com/calcom/cal.com/issues/456": 30.0,
        "https://github.com/calcom/cal.com/issues/789": 10.0,
    }


def test_algora_title_for_issue_url():
    assert _title_for("https://github.com/calcom/cal.com/issues/123") == \
        "calcom/cal.com — bounty on issue #123"
    assert _title_for("https://algora.io/not-an-issue") == "https://algora.io/not-an-issue"


def test_algora_fetch_gates_zero_orgs_and_drops_micro_bounties(monkeypatch):
    monkeypatch.setattr(
        "app.sources.algora.settings",
        SimpleNamespace(algora_orgs=["calcom", "emptyorg"], algora_min_usd=20.0, algora_max_per_org=15),
    )
    client = FakeClient(
        json_by_key={"shields/calcom": {"message": "$180 in bounties"},
                     "shields/emptyorg": {"message": "$0"}},
        text_by_key={"calcom/bounties": ALGORA_BOARD},
    )
    items = list(AlgoraSource(client=client).fetch())

    # $10 issue dropped (below ALGORA_MIN_USD); the $0 org is gated out before any board fetch.
    assert {it.reward_amount for it in items} == {150.0, 30.0}
    assert all(it.reward_rank == 2 and it.reward_currency == "USD" for it in items)
    assert all(it.canonical_url.startswith("https://github.com/") for it in items)
    assert not any("emptyorg" in url for url in client.text_calls)  # cheap badge gate worked


# ── ProductHunt: Atom feed → market evidence only, never a reward or a valuation amount ─

PH_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>CSVToAPI — turn CSVs into REST APIs</title>
    <link href="https://www.producthunt.com/posts/csvtoapi"/>
    <content type="html">&lt;p&gt;Upload a CSV, get an API. Doing $5k MRR already.&lt;/p&gt;</content>
    <published>2026-08-22T10:00:00Z</published>
  </entry>
</feed>"""


def test_producthunt_atom_is_market_evidence_never_earnable(monkeypatch):
    monkeypatch.setattr("app.sources.producthunt.settings", SimpleNamespace(producthunt_max_items=25))
    items = list(ProductHuntSource(client=FakeClient(text_by_key={"producthunt.com/feed": PH_ATOM})).fetch())
    assert len(items) == 1
    it = items[0]
    assert it.default_category == "showcase"
    assert it.reward_amount is None and it.reward_rank == 0
    assert it.valuation_amount is None  # PH carries NO money — even "$5k MRR" in the body
    assert it.canonical_url == "https://www.producthunt.com/posts/csvtoapi"
    assert it.raw_tags == ["producthunt"]


# ── Reddit: public Atom, free-text amount → grey valuation (never a green reward) ──────

REDDIT_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>[Hiring] Need an n8n workflow built — budget $300</title>
    <link href="https://www.reddit.com/r/forhire/comments/abc123/hiring_n8n/"/>
    <content type="html">&lt;p&gt;Looking for someone to build an n8n automation. Budget ~$300.&lt;/p&gt;</content>
    <author><name>u/some_user</name></author>
    <published>2026-08-21T08:00:00Z</published>
  </entry>
</feed>"""


def test_reddit_atom_freetext_amount_is_valuation_not_reward(monkeypatch):
    monkeypatch.setattr(
        "app.sources.reddit.settings",
        SimpleNamespace(reddit_user_agent="test-ua", reddit_subreddits=["forhire"],
                        reddit_listing="new", reddit_max_per_sub=25),
    )
    items = list(RedditSource(client=FakeClient(text_by_key={"reddit.com": REDDIT_ATOM})).fetch())
    assert len(items) == 1
    it = items[0]
    assert it.default_category == "freelance-gig"
    # Headline rule: a free-text "$300" is grey valuation, never a green earnable reward.
    assert it.reward_amount is None and it.reward_rank == 0
    assert it.valuation_amount == 300.0 and it.valuation_currency == "USD"
    assert "r/forhire" in it.raw_tags


def test_reddit_throttle_fails_soft_without_aborting_run(monkeypatch):
    """A persistent 429 (Reddit throttles by IP, so `net.get_text` raises after exhausting its
    retries) must fail SOFT — no exception, no items — and stop hammering the remaining subs,
    not raise and kill the whole source. This is the bug the first live smoke surfaced."""
    monkeypatch.setattr(
        "app.sources.reddit.settings",
        SimpleNamespace(reddit_user_agent="test-ua",
                        reddit_subreddits=["forhire", "n8n", "automation"],
                        reddit_listing="new", reddit_max_per_sub=25),
    )

    class ThrottleClient:
        def __init__(self):
            self.calls = 0

        def get_text(self, url, **_kw):
            self.calls += 1
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))

        def close(self):
            pass

    client = ThrottleClient()
    assert list(RedditSource(client=client).fetch()) == []  # fails soft, never raises
    assert client.calls == 1  # bailed after the first throttle, didn't hammer all three subs


# ── GitHub: label amount is earnable (structured); title amount is valuation (free text) ─

def test_github_label_amount_is_earnable_title_amount_is_valuation():
    src = GitHubSource(client=FakeClient())  # client is unused by _to_item

    labeled = src._to_item({
        "title": "Add OAuth support", "html_url": "https://github.com/o/r/issues/1",
        "labels": [{"name": "bounty"}, {"name": "💎 $250"}],
        "body": "help wanted here", "created_at": "2026-08-01T00:00:00Z"})
    assert labeled.reward_amount == 250.0 and labeled.reward_currency == "USD"
    assert labeled.reward_rank == 2 and labeled.valuation_amount is None

    titled = src._to_item({
        "title": "Build a $500 web scraper for us", "html_url": "https://github.com/o/r/issues/2",
        "labels": [{"name": "help wanted"}], "body": None, "created_at": "2026-08-01T00:00:00Z"})
    assert titled.reward_amount is None and titled.reward_rank == 0
    assert titled.valuation_amount == 500.0 and titled.valuation_currency == "USD"
