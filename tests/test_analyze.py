"""Phase 8–11 intelligence-layer tests — analysis, scoring, recommendations, radar reads.

Every test runs against in-memory SQLite with an injected `FakeLLMClient`, so the suite is
fully offline and deterministic — it never spends a real token, hits the network, or touches
data/projects.db (mirroring the seam-injection style of test_currency.py). The four promises
covered:
  * analyze — with a provider it extracts + writes the build spec and auto-scores; with none
    it self-disables cleanly; a garbage reply is skipped, not fatal (fail-soft, like currency);
  * scoring — pure and value-per-effort-tilted: shorter builds win all else equal;
  * recommend — buckets are honest filters (a "quick win" really is short; "showcase" needs
    portfolio strength) and "best value per hour" ranks by payoff/effort (adjustment #3);
  * db reads — the Market Radar signal/domain/score/hours/difficulty filters + sorts, and the
    detail page's row + price-evidence + fuzzy-sibling lookups.

api.py is a thin pass-through over these db functions (a fresh connection per request), so the
endpoint contract is exercised here at the db layer rather than by spinning up an HTTP client.
"""

from __future__ import annotations

import json
import sqlite3
from json import dumps as _dumps
from types import SimpleNamespace

import pytest

from app import db, recommend, scoring
from app.analyze import OpportunityAnalyzer
from app.llm import get_provider
from app.llm.openai_compat import ENDPOINTS, OpenAICompatProvider
from app.models import RawItem


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


# ── fakes + fixtures ───────────────────────────────────────────────────────────────

class FakeLLMClient:
    """Stands in for RateLimitedClient at the provider seam. Returns a canned OpenAI-shaped
    chat/completions body wrapping one analysis JSON, and counts how often it was called."""

    def __init__(self, reply):
        self._reply = reply
        self.calls = 0

    def post_json(self, url, *, json=None, headers=None):  # signature must match RateLimitedClient
        self.calls += 1
        content = self._reply if isinstance(self._reply, str) else _dumps(self._reply)
        return {"choices": [{"message": {"content": content}}]}

    def close(self):
        pass


def _provider(client: FakeLLMClient) -> OpenAICompatProvider:
    """A real Groq provider wired to the fake transport — exercises the true request/parse path."""
    return OpenAICompatProvider(ENDPOINTS["groq"], model="test-model", api_key="k", client=client)


def _reply(**overrides) -> dict:
    """A well-formed raw model reply (pre-coercion); override any field per test."""
    base = {
        "is_opportunity": True,
        "what_to_build": "A CLI that turns any CSV into a queryable REST API.",
        "problem": "Analysts need an API over ad-hoc CSVs without writing glue code.",
        "target_user": "data analysts",
        "suggested_stack": ["python", "fastapi", "pandas"],
        "implementation_approach": "Infer a schema from the header row, expose CRUD + filters.",
        "key_features": ["schema inference", "pagination", "filtering"],
        "difficulty": "easy",
        "est_hours": 6,
        "domains": ["data", "tools"],
        "ratings": {"demand": 5, "monetization": 3, "buildability": 5, "learning": 4,
                    "portfolio": 4, "reuse": 5, "complexity": 2, "confidence": 4},
        "notes": "",
    }
    base.update(overrides)
    return base


def add(conn, *, title="Build a thing", category="opensource", description="Need a tool for X.",
        signals=None, domains=None, technologies=None, reward_amount=None, reward_currency=None,
        reward_usd=None, opportunity_score=None, est_hours=None, difficulty=None, problem=None,
        analysis_json=None, analyzed_at=None, personal_status="new", listing_status="open",
        posted_date=None, possible_duplicate_of=None, url=None) -> int:
    """Insert one item straight into the DB (bypassing the ingest pipeline) and return its id."""
    def dump(v):
        return _dumps(v) if v is not None else None

    now = db.now_iso()
    cur = conn.execute(
        """INSERT INTO items
             (canonical_url, title, category, reward_amount, reward_currency, reward_usd,
              description, signals, domains, technologies, problem, opportunity_score,
              est_hours, difficulty, analysis_json, analyzed_at, posted_date,
              first_seen_at, last_seen_at, personal_status, listing_status, possible_duplicate_of)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (url or f"https://example.com/{title}".replace(" ", "-"), title, category,
         reward_amount, reward_currency, reward_usd, description, dump(signals), dump(domains),
         dump(technologies), problem, opportunity_score, est_hours, difficulty, analysis_json,
         analyzed_at, posted_date, now, now, personal_status, listing_status, possible_duplicate_of),
    )
    conn.commit()
    return int(cur.lastrowid)


def _analyzed(conn, *, title, est_hours, difficulty, score, ratings, domains=None,
              reward_usd=None) -> int:
    """Insert an already-analyzed+scored item (what `recommend` reads)."""
    blob = {"is_opportunity": True, "what_to_build": title, "problem": title,
            "est_hours": est_hours, "difficulty": difficulty, "domains": domains or [],
            "ratings": ratings, "score": score}
    return add(conn, title=title, est_hours=est_hours, difficulty=difficulty, problem=title,
               opportunity_score=score, analysis_json=_dumps(blob), analyzed_at=db.now_iso(),
               domains=domains, reward_usd=reward_usd)


# ── analyze: end-to-end offline ────────────────────────────────────────────────────

def test_analyze_writes_fields_and_autoscores(conn):
    """A configured provider fills problem/hours/difficulty/analysis_json + analyzed_at, and the
    run auto-scores (Phase 9) so the item lands fully ranked in one pass."""
    iid = add(conn, signals=["build_request"], domains=["data", "tools"])
    client = FakeLLMClient(_reply())

    with OpportunityAnalyzer(conn, _provider(client)) as an:
        stats = an.run(min_relevance=0)  # floor 0 so relevance weights don't gate the test

    assert client.calls == 1
    assert stats == {"analyzed": 1, "failed": 0, "candidates": 1, "scored": 1, "disabled": False}

    row = db.get_item(conn, iid)
    assert row["problem"]
    assert row["est_hours"] == 6.0
    assert row["difficulty"] == "easy"
    assert row["analyzed_at"] is not None
    assert row["opportunity_score"] and row["opportunity_score"] > 0

    blob = json.loads(row["analysis_json"])
    assert blob["is_opportunity"] is True
    assert blob["ratings"]["demand"] == 5
    assert "score" in blob and "score_breakdown" in blob  # scoring folded back in


def test_analyze_self_disables_without_provider(conn):
    """No provider (no key configured) → clean no-op, item left untouched, exit-0 semantics."""
    iid = add(conn, domains=["ai"])
    stats = OpportunityAnalyzer(conn, None).run()
    assert stats["disabled"] is True and stats["analyzed"] == 0
    assert db.get_item(conn, iid)["analyzed_at"] is None


def test_analyze_skips_malformed_positive_reply(conn):
    """A *positive* reply with no build spec at all is malformed → skipped (failed++), never
    aborting the run; the item stays unanalyzed so a later run can retry it."""
    iid = add(conn, domains=["ai"])
    client = FakeLLMClient({"is_opportunity": True, "ratings": {}})  # claims opportunity, no spec

    with OpportunityAnalyzer(conn, _provider(client)) as an:
        stats = an.run(min_relevance=0)

    assert stats["analyzed"] == 0 and stats["failed"] == 1
    assert db.get_item(conn, iid)["analyzed_at"] is None


def test_analyze_stores_negative_verdict(conn):
    """A confident is_opportunity=false reply (empty build spec, exactly as the prompt instructs
    for a finished product / job / off-topic post) is a completed judgment, NOT a failure: the
    item is analyzed + stored (so it's never re-sent), carries the model's reason, and is kept
    out of every recommendation bucket."""
    iid = add(conn, domains=["ai"])
    client = FakeLLMClient({"is_opportunity": False, "what_to_build": "", "problem": "",
                            "notes": "Describes an existing product, not a build request."})

    with OpportunityAnalyzer(conn, _provider(client)) as an:
        stats = an.run(min_relevance=0)

    assert stats["analyzed"] == 1 and stats["failed"] == 0
    row = db.get_item(conn, iid)
    assert row["analyzed_at"] is not None
    blob = json.loads(row["analysis_json"])
    assert blob["is_opportunity"] is False
    assert "existing product" in blob["problem"].lower()  # the model's reason is carried
    assert recommend.recommendations(conn, per_bucket=5) == []  # never "what to build next"


def test_get_provider_disabled_and_enabled_paths():
    """The factory self-disables (returns None) with no key or provider 'none', and builds a
    real provider when configured — the switch ingestion relies on to never require an LLM."""
    assert get_provider(SimpleNamespace(llm_provider="groq", llm_api_key="", llm_model="")) is None
    assert get_provider(SimpleNamespace(llm_provider="none", llm_api_key="x", llm_model="")) is None
    prov = get_provider(SimpleNamespace(llm_provider="groq", llm_api_key="x", llm_model=""))
    assert prov is not None and prov.name == "groq"


# ── scoring: pure, value-per-effort ────────────────────────────────────────────────

def _score(hours, **rating_overrides) -> float:
    ratings = {"demand": 5, "monetization": 4, "buildability": 5, "learning": 4,
               "portfolio": 4, "reuse": 5, "complexity": 2, "confidence": 5}
    ratings.update(rating_overrides)
    return scoring.compute({"ratings": ratings, "est_hours": hours, "is_opportunity": True})["score"]


def test_scoring_is_monotonic_in_effort():
    """All else equal, fewer hours → strictly higher score (the §9 value-per-effort tilt)."""
    assert _score(6) > _score(20) > _score(60)


def test_scoring_short_high_value_can_outrank_long_rich():
    """The headline §9 claim: a short high-reuse build outranks a long, richer-but-heavier one."""
    short = scoring.compute({"est_hours": 6, "is_opportunity": True,
        "ratings": {"demand": 5, "monetization": 3, "buildability": 5, "learning": 4,
                    "portfolio": 4, "reuse": 5, "complexity": 2, "confidence": 4}})["score"]
    long = scoring.compute({"est_hours": 50, "is_opportunity": True,
        "ratings": {"demand": 5, "monetization": 5, "buildability": 3, "learning": 4,
                    "portfolio": 5, "reuse": 3, "complexity": 4, "confidence": 4}})["score"]
    assert short > long


def test_scoring_penalizes_non_opportunity():
    """is_opportunity=false stays rankable but sinks far below the same item marked true."""
    r = {"demand": 5, "monetization": 5, "buildability": 5, "learning": 5, "portfolio": 5,
         "reuse": 5, "complexity": 1, "confidence": 5}
    good = scoring.compute({"ratings": r, "est_hours": 6, "is_opportunity": True})["score"]
    bad = scoring.compute({"ratings": r, "est_hours": 6, "is_opportunity": False})["score"]
    assert bad < good and bad < good * 0.3


# ── recommend: buckets are honest views ────────────────────────────────────────────

def test_recommend_buckets_filter_and_rank(conn):
    low_ratings = {"portfolio": 2, "monetization": 2, "learning": 2, "reuse": 2}
    high_ratings = {"portfolio": 5, "monetization": 5, "learning": 5, "reuse": 5}
    quick = _analyzed(conn, title="Quick", est_hours=4, difficulty="easy", score=70, ratings=low_ratings)
    mid = _analyzed(conn, title="Mid", est_hours=8, difficulty="medium", score=60, ratings=high_ratings)
    long = _analyzed(conn, title="Long", est_hours=40, difficulty="hard", score=55, ratings=high_ratings)

    buckets = {b["key"]: b for b in recommend.recommendations(conn, per_bucket=5)}

    # "quick win" predicate really is short (<=5h) — only the 4h build qualifies.
    assert {it["id"] for it in buckets["quick_win"]["items"]} == {quick}
    # under-10h keeps quick + mid, drops the 40h build.
    under = {it["id"] for it in buckets["under_10h"]["items"]}
    assert quick in under and mid in under and long not in under
    # "best value per hour" (adjustment #3) ranks by score/hours → 70/4 beats 60/8 beats 55/40.
    assert [it["id"] for it in buckets["per_hour"]["items"]] == [quick, mid, long]
    # "showcase" needs portfolio>=3 → the low-portfolio quick win is excluded.
    showcase = {it["id"] for it in buckets["showcase"]["items"]}
    assert quick not in showcase and mid in showcase and long in showcase


def test_recommend_empty_when_nothing_analyzed(conn):
    add(conn, domains=["ai"])  # ingested but not analyzed → no buckets
    assert recommend.recommendations(conn, per_bucket=5) == []


# ── db reads: Market Radar filters + sorts, detail lookups ─────────────────────────

def test_list_items_radar_filters(conn):
    ids = lambda rows: {r["id"] for r in rows}
    a = add(conn, title="AI paid", signals=["build_request", "paid"], domains=["ai"],
            opportunity_score=80, est_hours=5, difficulty="easy", analyzed_at=db.now_iso())
    b = add(conn, title="n8n hard", signals=["service_for_sale"], domains=["n8n", "automation"],
            opportunity_score=40, est_hours=30, difficulty="hard", analyzed_at=db.now_iso())
    add(conn, title="cyber unscored", signals=["competition"], domains=["cybersecurity"])
    bounty = add(conn, title="bounty", signals=["paid_bounty"], domains=["tools"])

    assert ids(db.list_items(conn, signal="paid")) == {a}          # not the paid_bounty item
    assert bounty not in ids(db.list_items(conn, signal="paid"))   # quoted match, not substring
    assert ids(db.list_items(conn, domain="n8n")) == {b}
    assert ids(db.list_items(conn, min_score=50)) == {a}           # NULL score excluded
    assert ids(db.list_items(conn, max_hours=10)) == {a}           # 30h and NULL-hours excluded
    assert ids(db.list_items(conn, difficulty="hard")) == {b}


def test_list_items_sort_orders(conn):
    hi = add(conn, title="hi", opportunity_score=90, est_hours=20, analyzed_at=db.now_iso())
    lo = add(conn, title="lo", opportunity_score=10, est_hours=2, analyzed_at=db.now_iso())
    assert [r["id"] for r in db.list_items(conn, sort="score")] == [hi, lo]
    assert [r["id"] for r in db.list_items(conn, sort="effort")] == [lo, hi]  # fewer hours first


def test_facet_counts_overlap_and_total(conn):
    add(conn, title="one", signals=["build_request", "paid"], domains=["ai", "tools"])
    add(conn, title="two", signals=["build_request"], domains=["ai"])
    facets = db.facet_counts(conn)
    assert facets["total"] == 2
    assert facets["signals"]["all"] == 2
    assert facets["signals"]["build_request"] == 2
    assert facets["signals"]["paid"] == 1
    assert facets["domains"]["ai"] == 2


def test_detail_row_sources_and_siblings(conn):
    def raw(name, src_url, text, amt, cur):
        return RawItem(source_name=name, source_url=src_url, canonical_url=src_url, title="x",
                       default_category="opensource", raw_reward_text=text,
                       reward_amount=amt, reward_currency=cur)

    iid = add(conn, title="Primary", domains=["ai"])
    now = db.now_iso()
    db.add_or_refresh_source(conn, iid, raw("Algora", "https://algora/x", "$500", 500, "USD"), now)
    db.add_or_refresh_source(conn, iid, raw("github", "https://gh/x", None, None, None), now)
    conn.commit()
    sib = add(conn, title="Primary (repost)", possible_duplicate_of=iid)

    assert db.get_item(conn, iid)["title"] == "Primary"
    sources = db.item_sources(conn, iid)
    assert {s["source_name"] for s in sources} == {"Algora", "github"}
    assert any(s["raw_reward_text"] == "$500" for s in sources)
    assert {s["id"] for s in db.duplicate_siblings(conn, iid)} == {sib}
