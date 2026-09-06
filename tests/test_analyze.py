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

from app import classify, db, recommend, scoring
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
        posted_date=None, possible_duplicate_of=None, url=None, is_opportunity=1) -> int:
    """Insert one item straight into the DB (bypassing the ingest pipeline) and return its id.

    `is_opportunity` defaults to 1 (visible) so the legacy filter tests see their rows; pass 0
    (AI-rejected) or None (unanalyzed) to exercise the Wave 5 hide-by-default behaviour."""
    def dump(v):
        return _dumps(v) if v is not None else None

    now = db.now_iso()
    cur = conn.execute(
        """INSERT INTO items
             (canonical_url, title, category, reward_amount, reward_currency, reward_usd,
              description, signals, domains, technologies, problem, opportunity_score,
              est_hours, difficulty, analysis_json, analyzed_at, posted_date,
              first_seen_at, last_seen_at, personal_status, listing_status,
              possible_duplicate_of, is_opportunity)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (url or f"https://example.com/{title}".replace(" ", "-"), title, category,
         reward_amount, reward_currency, reward_usd, description, dump(signals), dump(domains),
         dump(technologies), problem, opportunity_score, est_hours, difficulty, analysis_json,
         analyzed_at, posted_date, now, now, personal_status, listing_status,
         possible_duplicate_of, is_opportunity),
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
    assert row["is_opportunity"] == 1  # Wave 5: the keep verdict is lifted to its own column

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
    for a bug report / support question / finished product / job / off-topic post) is a completed
    judgment, NOT a failure: the item is analyzed + stored (so it's never re-sent), carries the
    model's reason, is kept out of every recommendation bucket, and — Wave 5 — is hidden from the
    default feed via its own column while still visible in the show_hidden debug view."""
    iid = add(conn, domains=["ai"])
    client = FakeLLMClient({"is_opportunity": False, "what_to_build": "", "problem": "",
                            "notes": "Describes an existing product, not a build request."})

    with OpportunityAnalyzer(conn, _provider(client)) as an:
        stats = an.run(min_relevance=0)

    assert stats["analyzed"] == 1 and stats["failed"] == 0
    row = db.get_item(conn, iid)
    assert row["analyzed_at"] is not None
    assert row["is_opportunity"] == 0  # Wave 5: reject persisted to the column, not just the blob
    blob = json.loads(row["analysis_json"])
    assert blob["is_opportunity"] is False
    assert "existing product" in blob["problem"].lower()  # the model's reason is carried
    assert recommend.recommendations(conn, per_bucket=5) == []  # never "what to build next"
    # Wave 6: a reject is NO LONGER hidden from the feed — it shows as a PLAIN (un-highlighted) card
    # so the limit still fills; is_opportunity=0 only denies it the highlighted "vetted" tier. Only
    # deterministic noise is hidden, and this item isn't noise. (show_hidden is still a superset.)
    feed = {r["id"]: r for r in db.list_items(conn)}
    assert iid in feed and feed[iid]["is_opportunity"] == 0
    assert iid in {r["id"] for r in db.list_items(conn, show_hidden=True)}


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


# ── Wave 6: fill the limit — deterministic noise (not the LLM verdict) gates the feed ────

def test_list_items_fills_limit_with_all_non_noise(conn):
    """Wave 6 reverses Wave 5: the feed no longer hides on the LLM verdict — it shows EVERY non-noise
    row so the limit is filled and the user self-selects. AI-approved (is_opportunity=1), AI-rejected
    (0) and un-analyzed (NULL) all appear; only a deterministic-NOISE row (is_noise=1) is hidden, and
    even that reappears under show_hidden. Category/facet badges track the visible (non-noise) set."""
    keep = add(conn, title="keep", domains=["ai"], is_opportunity=1)
    reject = add(conn, title="reject", domains=["ai"], is_opportunity=0)
    unvetted = add(conn, title="unvetted", domains=["ai"], is_opportunity=None)
    noise = add(conn, title="[Docs] fix a typo in the README", domains=["ai"], is_opportunity=None)
    conn.execute("UPDATE items SET is_noise = 1 WHERE id = ?", (noise,))
    conn.commit()

    # Default feed: all three non-noise rows regardless of verdict; the noise row is gone.
    assert {r["id"] for r in db.list_items(conn)} == {keep, reject, unvetted}
    # show_hidden is the debug view — it reveals the noise row too.
    assert {r["id"] for r in db.list_items(conn, show_hidden=True)} == {keep, reject, unvetted, noise}
    # The approved row still carries its verdict so the frontend can pick the highlight tier.
    by_id = {r["id"]: r for r in db.list_items(conn)}
    assert by_id[keep]["is_opportunity"] == 1 and by_id[reject]["is_opportunity"] == 0
    # Badges count the visible (non-noise) set by default, the full set under show_hidden.
    assert db.category_counts(conn)["all"] == 3
    assert db.category_counts(conn, show_hidden=True)["all"] == 4
    assert db.facet_counts(conn)["total"] == 3
    assert db.facet_counts(conn, show_hidden=True)["total"] == 4


def test_feed_diversity_cap_backfills_to_fill_limit():
    """Wave 6: _diversity still reserves slots for OTHER topics first (so a flood of n8n can't crowd
    them out), but then BACKFILLS the remaining slots from the over-cap items instead of dropping
    them — the feed must FILL the limit, not under-fill it. _primary_topic reads the MOST-SPECIFIC
    domain, so an n8n item counts as n8n (never the generic 'automation' it's also tagged)."""
    from app import api

    items = [{"id": i, "domains": ["n8n", "automation"]} for i in range(20)]
    items += [{"id": 100, "domains": ["ml"]}, {"id": 101, "domains": ["ai"]},
              {"id": 102, "domains": ["cybersecurity"]}]

    out = api._diversify(items, limit=10, max_share=0.3)
    topics = [api._primary_topic(it) for it in out]
    assert {"ml", "ai", "cybersecurity"} <= set(topics)   # other topics get their reserved slots FIRST
    assert len(out) == 10                                  # the limit is FILLED (the Wave 6 goal)
    assert topics.count("n8n") == 7                        # 3 reserved-cap + 4 backfilled to reach 10
    assert api._primary_topic({"domains": ["n8n", "automation"]}) == "n8n"


def test_migration_adds_and_backfills_is_opportunity():
    """The additive migration: on a DB that predates the column it is added and backfilled from
    each row's stored verdict — false→0, true→1, and a garbage/absent blob→1 (keep), so an
    upgrade never silently hides a previously-visible item."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)  # current schema (already has the column)
    rej = add(c, title="rej", analysis_json=_dumps({"is_opportunity": False}), analyzed_at=db.now_iso())
    kep = add(c, title="kep", analysis_json=_dumps({"is_opportunity": True}), analyzed_at=db.now_iso())
    junk = add(c, title="junk", analysis_json="{not valid json", analyzed_at=db.now_iso())

    # Simulate a pre-Wave-5 DB, then re-run the migration.
    c.execute("ALTER TABLE items DROP COLUMN is_opportunity")
    c.commit()
    db._migrate(c)

    verdict = {r["id"]: r["is_opportunity"]
               for r in c.execute("SELECT id, is_opportunity FROM items")}
    assert verdict[rej] == 0
    assert verdict[kep] == 1
    assert verdict[junk] == 1  # malformed blob degrades to keep, never raises mid-migration
    c.close()


def test_is_noise_detector_flags_junk_spares_paid():
    """classify.is_noise catches — deterministically, before any LLM — the junk the feed shouldn't
    show: docs/discussion/support/question titles (source-agnostic) and GitHub issue-tracker cruft
    (bug/CI/chore, github only). A money/build signal ALWAYS overrides, so a paid ask is never
    dropped even when its title looks noisy."""
    is_noise = classify.is_noise
    # Source-agnostic noise (fires on any source).
    assert is_noise("[Docs] document the config flags")
    assert is_noise("[D] what tech stack do you use?")
    assert is_noise("How do I center a div?")
    assert is_noise("Best library for parsing PDFs?")
    # GitHub-only issue-tracker noise: fires for github, spared elsewhere.
    assert is_noise("[Bug] crash on startup", source_name="github")
    assert is_noise("CI failed on main", source_name="github")
    assert is_noise("chore(deps): bump lodash", source_name="github")
    assert not is_noise("[Bug] crash on startup", source_name="reddit")  # not a github tracker
    # Real build asks survive — nothing here is noise.
    assert not is_noise("Build me an n8n pipeline that syncs Stripe to Sheets")
    assert not is_noise("Looking for a Python script to rename files")
    # A MONEY/contest signal beats a noisy-looking title (a bounty on a "[Docs]" issue is real).
    assert not is_noise("[Docs] $500 to write our API reference", signals=["paid_bounty"])
    assert not is_noise("How do I automate invoicing? (paying)", signals=["paid"])
    # …but build_request does NOT override — it over-fires on r/ML "[D]" discussions, so it must not
    # be able to rescue one (this is the leak Wave 6 closed).
    assert is_noise("WTF is a World Model? [D]", signals=["build_request"])


def test_migration_adds_and_backfills_is_noise():
    """The Wave 6 additive migration mirrors Wave 5's: on a DB predating the column, is_noise is
    added and BACKFILLED by running the deterministic detector over every stored row's title +
    signals — so the legacy junk (docs/discussion) already sitting in the feed gets retro-hidden
    without a re-scrape, while clean rows and paid asks (signal override) stay visible."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)  # current schema (already has the column)
    docs = add(c, title="[Docs] tidy the README")
    disc = add(c, title="[D] anyone else seeing this?")
    real = add(c, title="Build a Shopify inventory sync tool")
    paid = add(c, title="[Docs] rewrite our docs", signals=["paid_bounty"])  # override → not noise

    # Simulate a pre-Wave-6 DB, then re-run the migration.
    c.execute("ALTER TABLE items DROP COLUMN is_noise")
    c.commit()
    db._migrate(c)

    flag = {r["id"]: r["is_noise"] for r in c.execute("SELECT id, is_noise FROM items")}
    assert flag[docs] == 1
    assert flag[disc] == 1
    assert flag[real] == 0
    assert flag[paid] == 0  # money/build signal overrides a noisy title, even in backfill
    c.close()
