"""Wave 4 tests — sections, concurrent fetch, cross-provider fallback, the Obscura bridge.

All offline and deterministic (mirrors test_analyze/test_wave3_*): no real token, no network,
no touching data/projects.db. The Wave 4 promises covered here:
  * headless bridge — fail-soft exactly like net.get_text: missing binary / nonzero exit /
    timeout → "" (never raises); a success returns stdout and the command carries the
    stealth/quiet/dump flags with the nav budget kept a settle-headroom under the wall-clock.
  * Upwork source — OFF by default and self-skips when the binary is absent (no dead links,
    no crash); when on, a rendered tile's fixed budget becomes grey valuation (rank 0, never an
    earnable reward) and hourly framing ("$40/hr") is dropped.
  * supply-side filter — is_seeking_work catches "[FOR HIRE]"/"available for freelance work"/
    "open to work" self-ads but never a demand post ("[HIRING]", "seeking a freelancer").
  * sections axis — the three section-bearing sources declare the right class attr, and the
    pipeline stamps section onto every item; a cash-prize hackathon promoted to paid-bounty
    still lands in competitions (section is a separate axis from category).
  * concurrent fetch — pipeline.run drains sources in parallel and isolates a failing one
    (source_errors=1) while the rest still ingest.
  * MultiProvider — fails over to the next provider only on a rate-limit/overload error; a
    genuine LLMError surfaces immediately (retrying the chain would just burn tokens).
"""

from __future__ import annotations

import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from app import classify, db, headless, pipeline
from app.llm.base import (
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    MultiProvider,
    get_provider_for,
)
from app.models import RawItem
from app.sources import upwork
from app.sources.base import Source
from app.sources.devpost import DevpostSource
from app.sources.github import GitHubSource
from app.sources.hn import HackerNewsSource
from app.sources.kaggle import KaggleSource
from app.sources.remotive import RemotiveSource
from app.sources.upwork import UpworkSource


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


# ── shared fakes ─────────────────────────────────────────────────────────────────────

def _boom_render(*args, **kwargs):
    raise AssertionError("headless.render must not be called on the skip path")


def _boom_run(*args, **kwargs):
    raise AssertionError("subprocess.run must not be called when no binary is present")


class _RunRecorder:
    """Stands in for subprocess.run: records the command/kwargs, then returns a canned
    CompletedProcess-shaped result (or raises a pre-set exception)."""

    def __init__(self, *, returncode=0, stdout=b"", stderr=b"", raises=None):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.raises = raises
        self.cmd = None
        self.kwargs = None

    def __call__(self, cmd, **kwargs):
        self.cmd = cmd
        self.kwargs = kwargs
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


class FakeSource(Source):
    """A pipeline source with canned items — or one that raises, to test failure isolation."""

    def __init__(self, name, section="ideas", items=None, boom=False):
        self.name = name
        self.section = section
        self._items = items or []
        self._boom = boom

    def fetch(self):
        if self._boom:
            raise RuntimeError("simulated source failure")
        yield from self._items


def _item(source, url, title, desc):
    return RawItem(source_name=source, source_url=url, canonical_url=url,
                   title=title, default_category="opensource", description=desc)


# ── headless bridge: fail-soft contract ────────────────────────────────────────────────

def test_headless_unavailable_returns_empty(monkeypatch):
    """No binary → is_available False and render "" — without even spawning a subprocess."""
    monkeypatch.setattr(headless, "_locate_binary", lambda: None)
    monkeypatch.setattr(headless.subprocess, "run", _boom_run)
    assert headless.is_available() is False
    assert headless.render("https://example.com") == ""


def test_headless_success_returns_stdout_with_stealth_quiet(monkeypatch):
    """A clean exit returns decoded stdout; the command carries --stealth/--quiet/--dump html
    and hands Obscura a nav budget a settle-headroom under the wall-clock timeout."""
    monkeypatch.setattr(headless, "_locate_binary", lambda: "/fake/obscura")
    rec = _RunRecorder(returncode=0, stdout=b"<html>ok</html>")
    monkeypatch.setattr(headless.subprocess, "run", rec)

    out = headless.render("https://example.com/x")  # default timeout=45

    assert out == "<html>ok</html>"
    assert rec.cmd[:3] == ["/fake/obscura", "fetch", "https://example.com/x"]
    for flag in ("--stealth", "--quiet", "--dump", "html", "--timeout"):
        assert flag in rec.cmd
    assert rec.kwargs["timeout"] == 45
    # nav budget = max(10, 45 - 15) settle-headroom = 30, so Obscura's own hard-timeout fires first
    assert rec.cmd[rec.cmd.index("--timeout") + 1] == "30"


def test_headless_nonzero_exit_returns_empty(monkeypatch):
    monkeypatch.setattr(headless, "_locate_binary", lambda: "/fake/obscura")
    monkeypatch.setattr(headless.subprocess, "run",
                        _RunRecorder(returncode=2, stderr=b"cloudflare blocked\n"))
    assert headless.render("https://example.com") == ""


def test_headless_timeout_returns_empty(monkeypatch):
    monkeypatch.setattr(headless, "_locate_binary", lambda: "/fake/obscura")
    monkeypatch.setattr(headless.subprocess, "run",
                        _RunRecorder(raises=subprocess.TimeoutExpired(cmd="obscura", timeout=45)))
    assert headless.render("https://example.com") == ""


# ── Upwork source: off by default, budget → valuation ──────────────────────────────────

_UPWORK_HTML = """
<html><body>
  <section>
    <div data-test="JobTile">
      <a href="/jobs/Build-a-web-scraper_~012345/">Build a web scraper</a>
      <img src="thumb.png">
      <span>Fixed-price - Est. budget: $500 - Need a Python scraper for product data.</span>
    </div>
    <div class="job-tile">
      <a href="/jobs/Ongoing-n8n-help_~067890/">n8n automation help</a>
      <span>Hourly: $40/hr - Ongoing n8n workflow maintenance and tweaks.</span>
    </div>
  </section>
</body></html>
"""


def test_upwork_skips_when_disabled(monkeypatch):
    """UPWORK_ENABLED=false → yields nothing and never renders (the default state)."""
    monkeypatch.setattr(upwork, "settings", SimpleNamespace(upwork_enabled=False))
    monkeypatch.setattr(upwork.headless, "render", _boom_render)
    assert list(UpworkSource().fetch()) == []


def test_upwork_skips_when_binary_absent(monkeypatch):
    """Enabled but no Obscura binary → self-skip cleanly (fail-soft, no dead links)."""
    monkeypatch.setattr(upwork, "settings", SimpleNamespace(upwork_enabled=True))
    monkeypatch.setattr(upwork.headless, "is_available", lambda: False)
    monkeypatch.setattr(upwork.headless, "render", _boom_render)
    assert list(UpworkSource().fetch()) == []


def test_upwork_parses_tiles_budget_as_valuation(monkeypatch):
    """A fixed budget becomes grey valuation (rank 0, never an earnable reward); an hourly rate
    is dropped (parse_any_amount skips "$40/hr"); job URLs are absolutized to upwork.com."""
    monkeypatch.setattr(upwork, "settings", SimpleNamespace(
        upwork_enabled=True, upwork_queries=["python scraper"], upwork_max_per_query=10))
    monkeypatch.setattr(upwork.headless, "is_available", lambda: True)
    monkeypatch.setattr(upwork.headless, "render", lambda *a, **k: _UPWORK_HTML)

    by_title = {it.title: it for it in UpworkSource().fetch()}
    assert set(by_title) == {"Build a web scraper", "n8n automation help"}

    scraper = by_title["Build a web scraper"]
    assert scraper.valuation_amount == 500.0
    assert scraper.valuation_currency == "USD"
    assert scraper.reward_rank == 0          # valuation is never scored, never an earnable reward
    assert scraper.reward_amount is None
    assert scraper.canonical_url == "https://www.upwork.com/jobs/Build-a-web-scraper_~012345/"

    hourly = by_title["n8n automation help"]
    assert hourly.valuation_amount is None   # "$40/hr" is hourly framing → not a fixed valuation
    assert hourly.reward_amount is None


# ── supply-side filter (Wave 4) ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "[FOR HIRE] Senior Python dev available",
    "Experienced n8n builder — available for freelance work",
    "Open to work: automation engineer",
    "Hire me for your next AI project",
])
def test_is_seeking_work_matches_supply_side(text):
    item = RawItem(source_name="reddit", source_url="u", canonical_url="u",
                   title=text, default_category="freelance-gig")
    assert classify.is_seeking_work(item) is True


@pytest.mark.parametrize("text", [
    "[HIRING] need an n8n workflow built",
    "Seeking a freelancer to build a scraper",
    "We are looking for someone to build an AI agent",
    "Build an automation pipeline for invoice processing",
])
def test_is_seeking_work_ignores_demand_side(text):
    item = RawItem(source_name="reddit", source_url="u", canonical_url="u",
                   title=text, default_category="freelance-gig")
    assert classify.is_seeking_work(item) is False


# ── sections axis ──────────────────────────────────────────────────────────────────────

def test_source_section_class_attrs():
    """Competitions = devpost/kaggle, jobs = remotive, everything else inherits ideas."""
    assert DevpostSource.section == "competitions"
    assert KaggleSource.section == "competitions"
    assert RemotiveSource.section == "jobs"
    assert GitHubSource.section == "ideas"
    assert HackerNewsSource.section == "ideas"
    assert UpworkSource.section == "ideas"


def test_drain_source_stamps_section_and_isolates_errors():
    """_drain_source stamps the source's section onto each item and returns (items, error)
    instead of raising — the failure-isolation seam Phase 2 turns into source_errors."""
    ok = FakeSource("s", "competitions", [_item("s", "u1", "AI tool", "a reusable AI tool")])
    items, err = pipeline._drain_source(ok)
    assert err is None and items[0].section == "competitions"

    items2, err2 = pipeline._drain_source(FakeSource("b", "ideas", boom=True))
    assert items2 == [] and isinstance(err2, RuntimeError)


def test_section_survives_paid_bounty_promotion(conn):
    """A cash-prize hackathon carries a reward, so it's promoted to paid-bounty at ingest — but
    section is a separate axis, so it still lands in competitions (the reason section exists)."""
    item = RawItem(source_name="devpost", source_url="https://devpost.com/h1",
                   canonical_url="https://devpost.com/h1", title="Cash-prize AI hackathon",
                   default_category="competition", section="competitions",
                   reward_amount=5000.0, reward_currency="USD", reward_rank=2)
    db.insert_item(conn, item, item.canonical_url, db.now_iso())

    row = conn.execute("SELECT category, section FROM items").fetchone()
    assert row["category"] == "paid-bounty"   # reward → promoted under `category`
    assert row["section"] == "competitions"   # …but section is unaffected


# ── concurrent fetch: isolation + section stamping end-to-end ───────────────────────────

def test_pipeline_isolates_failure_and_stamps_sections(tmp_path, monkeypatch):
    """pipeline.run drains sources concurrently: a raising source is isolated (source_errors=1)
    while the healthy ones still ingest, each row stamped with its source's section."""
    dbfile = tmp_path / "wave4.db"

    def fake_connect():
        c = sqlite3.connect(dbfile)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON;")
        return c

    monkeypatch.setattr(pipeline.db, "connect", fake_connect)   # never touch the real DB
    monkeypatch.setattr(pipeline, "settings", SimpleNamespace(
        scan_item_cap=0, min_relevance=1, max_items_per_source=100,
        scan_source_floor=0, listing_grace_days=30,
        jobs_max_per_source=100, github_require_bounty=True))

    ideas = FakeSource("fake_ideas", "ideas", [
        _item("fake_ideas", "https://x.test/i1", "[HIRING] Build an AI automation agent",
              "Looking for a developer: a reusable automation workflow for small teams to run n8n jobs."),
    ])
    comps = FakeSource("fake_comps", "competitions", [
        _item("fake_comps", "https://x.test/c1", "AI hackathon: build an ML pipeline",
              "A weekend competition to build a machine learning data pipeline prototype."),
    ])
    boom = FakeSource("fake_boom", "ideas", boom=True)

    stats = pipeline.run([ideas, boom, comps])

    assert stats["source_errors"] == 1     # only the boom source failed
    assert stats["fetched"] == 2           # both healthy items were pulled + cleared the gates

    c = sqlite3.connect(dbfile)
    c.row_factory = sqlite3.Row
    rows = {r["title"]: r["section"] for r in c.execute("SELECT title, section FROM items")}
    c.close()
    assert rows == {
        "[HIRING] Build an AI automation agent": "ideas",
        "AI hackathon: build an ML pipeline": "competitions",
    }


# ── MultiProvider: cross-provider fallback ──────────────────────────────────────────────

class _FakeProv(LLMProvider):
    """A provider that returns a canned dict or raises a pre-set exception, counting calls."""

    def __init__(self, name, *, result=None, exc=None):
        self.name = name
        self.model = "m"
        self.api_key = "k"
        self._client = None
        self._owns_client = False
        self._result = result
        self._exc = exc
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._result

    def close(self):
        pass


def test_multiprovider_fails_over_on_rate_limit():
    primary = _FakeProv("groq", exc=LLMRateLimitError("429 rate limit"))
    secondary = _FakeProv("nvidia", result={"ok": True})
    mp = MultiProvider([primary, secondary])

    assert mp.complete_json("s", "u") == {"ok": True}
    assert primary.calls == 1 and secondary.calls == 1
    assert mp.name == "multi(groq→nvidia)"


def test_multiprovider_surfaces_non_rate_error_without_fallback():
    """A genuine (non-rate) LLMError would fail on every provider, so it surfaces immediately —
    the chain is NOT retried (that would only burn tokens)."""
    primary = _FakeProv("groq", exc=LLMError("malformed request"))
    secondary = _FakeProv("nvidia", result={"ok": True})
    mp = MultiProvider([primary, secondary])

    with pytest.raises(LLMError):
        mp.complete_json("s", "u")
    assert primary.calls == 1 and secondary.calls == 0


def test_multiprovider_raises_when_all_rate_limited():
    a = _FakeProv("groq", exc=LLMRateLimitError("429"))
    b = _FakeProv("nvidia", exc=LLMRateLimitError("overloaded"))
    mp = MultiProvider([a, b])

    with pytest.raises(LLMRateLimitError):
        mp.complete_json("s", "u")
    assert a.calls == 1 and b.calls == 1


def test_multiprovider_single_provider_keeps_its_name():
    only = _FakeProv("groq", result={"x": 1})
    mp = MultiProvider([only])
    assert mp.name == "groq"                 # a one-element chain is transparent
    assert mp.complete_json("s", "u") == {"x": 1}


def test_multiprovider_rotates_start_provider_across_calls():
    """Wave 6 dual-LLM load-split: successive complete_json calls START on a rotating provider so
    Groq and NVIDIA run concurrently (~2× throughput) instead of everything piling onto providers[0]
    and only spilling on a 429. Failover is preserved (each call still walks the whole chain), but
    with both providers healthy the traffic SPREADS — over a 2-provider chain, calls alternate."""
    a = _FakeProv("groq", result={"p": "groq"})
    b = _FakeProv("nvidia", result={"p": "nvidia"})
    mp = MultiProvider([a, b])

    # Call 1 starts at groq, call 2 rotates to nvidia — each is the starting (and, since both
    # succeed, the ONLY) provider hit for that call.
    assert mp.complete_json("s", "u") == {"p": "groq"}
    assert mp.complete_json("s", "u") == {"p": "nvidia"}
    assert a.calls == 1 and b.calls == 1
    # A third call wraps back to groq — round-robin, not a one-shot bias.
    assert mp.complete_json("s", "u") == {"p": "groq"}
    assert a.calls == 2 and b.calls == 1


# ── get_provider_for: analyze wiring ────────────────────────────────────────────────────

def test_get_provider_for_analyze_builds_multiprovider_chain():
    """With ≥2 keys and no injected client, the analyze provider is a MultiProvider chaining the
    primary ahead of the other keyed OpenAI-compatible providers (Groq↔NVIDIA fail-over)."""
    cfg = SimpleNamespace(
        llm_analyze_provider="nvidia", llm_provider="groq", llm_analyze_model="",
        llm_api_key="gkey", provider_keys={"nvidia": "nkey", "groq": "gkey"},
        llm_min_interval_seconds=0.0,
    )
    prov = get_provider_for("analyze", cfg)
    assert isinstance(prov, MultiProvider)
    assert [p.name for p in prov._providers] == ["nvidia", "groq"]


def test_get_provider_for_analyze_injected_client_is_single_provider():
    """An injected client (the test seam) yields a bare single provider — never a MultiProvider —
    so existing single-fake analyze tests keep exercising the real request/parse path."""
    cfg = SimpleNamespace(
        llm_analyze_provider="groq", llm_provider="groq", llm_analyze_model="test-model",
        llm_api_key="gkey", provider_keys={"groq": "gkey"}, llm_min_interval_seconds=0.0,
    )
    prov = get_provider_for("analyze", cfg, client=object())
    assert not isinstance(prov, MultiProvider)
    assert prov.name == "groq"
