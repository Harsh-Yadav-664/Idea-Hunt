"""Wave 9 Ideas: direct-task sources (Freelancer.com, Opire, Superteam Earn) + deterministic self score
+ blended ranking. Offline; fixtures mirror the real API shapes captured 2026-09-20."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

import pytest

from app import classify, db, selfscore
from app.models import RawItem
from app.sources import freelancer, opire, superteam

NOW = time.time()


def _fl(**over):
    p = {
        "title": "Build a Shopify landing page", "seo_url": "shopify/Build-landing-page", "type": "fixed",
        "currency": {"code": "USD", "sign": "$", "exchange_rate": 1.0},
        "budget": {"minimum": 200.0, "maximum": 400.0}, "time_submitted": NOW - 3600,
        "bid_stats": {"bid_count": 4}, "upgrades": {}, "description": "Need a clean landing page.",
        "jobs": [{"name": "Shopify"}, {"name": "Website Design"}],
    }
    p.update(over)
    return p


def test_freelancer_keeps_buildable_fixed_brief_as_earnable_reward():
    it = freelancer.to_item(_fl(), NOW)
    assert it.reward_amount == 300 and it.reward_currency == "USD" and it.reward_rank == 2
    assert it.default_category == "freelance-gig" and "4 bids so far" in it.description
    assert it.canonical_url == "https://www.freelancer.com/projects/shopify/Build-landing-page"


@pytest.mark.parametrize("over", [
    {"type": "hourly"},
    {"upgrades": {"NDA": True}},
    {"time_submitted": NOW - 40 * 86400},
    {"bid_stats": {"bid_count": 200}},
    {"jobs": [{"name": "Graphic Design"}]},                        # no software skill tag
    {"title": "Interior architecture renders"},                    # non-software title
    {"budget": {"minimum": 5.0, "maximum": 10.0}},                 # below the minimum budget
])
def test_freelancer_drops_unsuitable(over):
    assert freelancer.to_item(_fl(**over), NOW) is None


def test_freelancer_converts_foreign_currency_to_usd():
    it = freelancer.to_item(_fl(currency={"code": "AUD", "sign": "$", "exchange_rate": 0.65},
                                budget={"minimum": 400.0, "maximum": 600.0}), NOW)
    assert it.reward_currency == "USD" and it.reward_amount == 325.0


def _op(**over):
    r = {"title": "[BOUNTY] Add SSO [$500]", "url": "https://github.com/acme/app/issues/9",
         "createdAt": int(NOW * 1000), "pendingPrice": {"value": 50000, "unit": "USD_CENT"},
         "programmingLanguages": ["TypeScript"], "tryingUsers": [{}, {}],
         "organization": {"name": "acme"}, "project": {"name": "app", "url": "https://github.com/acme/app"}}
    r.update(over)
    return r


def test_opire_maps_bounty_and_merges_with_github_identity():
    it = opire.to_item(_op(), NOW)
    assert it.reward_amount == 500 and it.reward_rank == 2 and it.title == "Add SSO [$500]"
    assert it.canonical_url == "https://github.com/acme/app/issues/9" and "2 people already trying" in it.description


@pytest.mark.parametrize("over", [
    {"title": "\U0001F3AF Fix race condition"},                    # farmed-bounty prefix
    {"title": "[Test] verification"},
    {"title": "Big one", "pendingPrice": {"value": 190948000, "unit": "USD_CENT"}},  # implausible amount
    {"createdAt": int((NOW - 400 * 86400) * 1000)},
])
def test_opire_drops_spam_and_implausible(over):
    assert opire.to_item(_op(**over), NOW) is None


def test_opire_repo_gate_fails_closed_on_forks_and_errors(monkeypatch):
    class Client:
        def __init__(self, repo=None, boom=False):
            self.repo, self.boom = repo, boom

        def get_json(self, url, **kw):
            if self.boom:
                raise RuntimeError("rate limited")
            return self.repo

        def close(self):
            pass

    good = opire.OpireSource(Client({"fork": False, "archived": False, "stargazers_count": 900}))
    assert good._repo_ok("https://github.com/acme/app") is True
    assert opire.OpireSource(Client({"fork": True, "stargazers_count": 900}))._repo_ok("https://github.com/a/b") is False
    assert opire.OpireSource(Client({"fork": False, "stargazers_count": 3}))._repo_ok("https://github.com/a/b") is False
    assert opire.OpireSource(Client(boom=True))._repo_ok("https://github.com/a/b") is False


def _st(**over):
    r = {"title": "Build an AI agent for our dashboard", "slug": "build-agent", "type": "bounty",
         "rewardAmount": 800, "token": "USDC", "status": "OPEN", "isWinnersAnnounced": False,
         "deadline": "2026-10-05T00:00:00.000Z", "sponsor": {"name": "Acme"}, "_count": {}}
    r.update(over)
    return r


def test_superteam_keeps_paid_build_task():
    it = superteam.to_item(_st(), "<p>Ship a working agent.</p>")
    assert it.reward_amount == 800 and it.application_deadline == "2026-10-05"
    assert it.source_url == "https://earn.superteam.fun/listing/build-agent" and "no bidding" in it.description


@pytest.mark.parametrize("over", [
    {"title": "Create a viral tweet thread"}, {"token": "SOL"}, {"rewardAmount": 10},
    {"isWinnersAnnounced": True}, {"title": "Write a blog article"},
])
def test_superteam_drops_content_and_non_stable(over):
    assert superteam.to_item(_st(**over)) is None


# ── self score ───────────────────────────────────────────────────────────────────────────
def _row(**kw):
    base = {"title": "Build a RAG chatbot", "description": "x" * 700, "domains": '["ai","rag"]',
            "reward_usd": 500.0, "valuation_amount": None, "posted_date": "2026-09-19",
            "first_seen_at": "2026-09-19"}
    base.update(kw)
    return base


NOW_DT = datetime(2026, 9, 20, tzinfo=timezone.utc)


def test_selfscore_rewards_money_directness_fit_and_freshness():
    good, parts = selfscore.compute(_row(), ["superteam"], NOW_DT)
    weak, _ = selfscore.compute(_row(reward_usd=None, domains='["cybersecurity"]', description="short",
                                     posted_date="2026-05-01"), ["producthunt"], NOW_DT)
    assert good > weak and 0 <= weak < good <= 100
    assert parts["money"] > 15 and parts["directness"] == 20 and parts["fit"] == 20


def test_selfscore_penalizes_crowded_bidding_and_prefers_ai_over_cyber():
    few, _ = selfscore.compute(_row(description="2 bids so far. " + "x" * 300), ["freelancer"], NOW_DT)
    many, _ = selfscore.compute(_row(description="60 bids so far. " + "x" * 300), ["freelancer"], NOW_DT)
    cyber, _ = selfscore.compute(_row(domains='["cybersecurity"]'), ["freelancer"], NOW_DT)
    ai, _ = selfscore.compute(_row(domains='["ai"]'), ["freelancer"], NOW_DT)
    assert few > many and ai > cyber


def test_web_domain_recognizes_website_requests():
    item = RawItem(source_name="reddit", source_url="u", canonical_url="u", title="Need a landing page built",
                   default_category="freelance-gig", description="Looking for a dev to build a Shopify store website")
    classify.enrich(item)
    assert "web" in item.domains


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    yield c
    c.close()


def test_run_selfscore_scores_every_open_ideas_row_and_blend_orders_them(conn):
    def add(url, title, reward, domains, ai=None):
        it = RawItem(source_name="superteam", source_url=url, canonical_url=url, title=title,
                     default_category="freelance-gig", description="x" * 500, reward_amount=reward,
                     reward_currency="USD", reward_usd=reward, section="ideas", domains=domains,
                     posted_date="2026-09-19")
        iid = db.insert_item(conn, it, url, db.now_iso())
        if ai is not None:
            conn.execute("UPDATE items SET opportunity_score = ?, is_opportunity = 1 WHERE id = ?", (ai, iid))
        return iid

    rich = add("https://a/1", "Build AI agent", 2000.0, ["ai", "agents"])
    poor = add("https://a/2", "Fix css", None, ["tools"])
    ai_only = add("https://a/3", "Analyzed thing", 50.0, ["tools"], ai=95)
    conn.commit()
    assert selfscore.run_selfscore(conn) == 3
    scores = {r["id"]: r["self_score"] for r in conn.execute("SELECT id, self_score FROM items")}
    assert all(v is not None for v in scores.values()) and scores[rich] > scores[poor]
    order = [r["id"] for r in db.list_items(conn, sort="radar")]
    assert order[0] == rich                          # a $2,000 AI-agent bounty leads even un-analyzed (Wave 10)
    assert order.index(ai_only) < order.index(poor)  # AI approval is a boost over an equal unpaid item


def test_selfscore_caps_directness_for_non_actionable_posts():
    task, tparts = selfscore.compute(_row(signals='["build_request"]'), ["reddit"], NOW_DT)
    chat, cparts = selfscore.compute(_row(signals='["service_for_sale"]'), ["reddit"], NOW_DT)
    assert tparts["directness"] == 12 and cparts["directness"] == 6 and task > chat
