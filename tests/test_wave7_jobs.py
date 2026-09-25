"""Wave 7 tests — the Jobs Radar: résumé-matched intern/new-grad finder.

All offline and deterministic (mirrors test_wave4): no real token, no network, no touching
data/projects.db. The Wave 7 promises covered here:
  * deterministic eligibility gate — job_ineligible drops the UNAMBIGUOUS disqualifiers a 2027
    new-grad can't get (senior/lead/staff/… titles, an explicit 3+-year floor) and KEEPS
    intern/new-grad/plain roles (incl. "manager", which is deliberately not a senior word) for
    the LLM to judge.
  * ATS parse — a fake Greenhouse dict / Lever array parse (pure, no network) into a RawItem with
    section='jobs', the direct apply URL as canonical_url, company/location/work_mode, and a wage
    that is NEVER an earnable reward.
  * Obscura job scrapers — self-skip cleanly when disabled or the binary is absent (no dead links).
  * pipeline jobs-branch — a relevance-0 job (that the Ideas gates would drop) is KEPT, while an
    expired deadline or a senior title is dropped; the same bland listing on an Ideas source is
    dropped at the relevance floor (the reason jobs need their own branch).
  * profile — save→get round-trips and a partial update never wipes the résumé.
  * jobmatch — a JobMatcher over an injected fake provider writes the lifted columns + the blob,
    a salary rides valuation (not reward), and no provider self-disables without touching the row.
  * scoring isolation — analyzed_items excludes jobs by default (a scored idea appears, a job
    never does), so rescore/recommend ignore jobs.
  * list_jobs — orders by the 'match' sort and honors eligible_only + include_expired; job_facets
    tallies match what the default view shows.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from app import classify, db, jobfilter, pipeline
from app.jobmatch import JobMatcher, _coerce_match
from app.llm import LLMProvider
from app.models import RawItem
from app.sources import jobscrape
from app.sources._jobutil import location_is_india, location_label, location_rank
from app.sources.ats import GreenhouseSource, LeverSource
from app.sources.jobscrape import CutshortSource, IndeedSource, NaukriSource, WellfoundSource


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


# ── shared fakes / helpers ─────────────────────────────────────────────────────────────

def _boom_render(*args, **kwargs):
    raise AssertionError("headless.render must not be called on the self-skip path")


def _item(source, url, title, desc):
    return RawItem(source_name=source, source_url=url, canonical_url=url,
                   title=title, default_category="opensource", description=desc)


def _job(source, url, title, desc, *, deadline=None, work_mode=None, company=None):
    return RawItem(source_name=source, source_url=url, canonical_url=url, title=title,
                   default_category="company-job", section="jobs", description=desc,
                   application_deadline=deadline, work_mode=work_mode, company=company)


def _insert_job(conn, url, title, *, deadline=None, posted="2026-08-01"):
    item = RawItem(source_name="greenhouse", source_url=url, canonical_url=url, title=title,
                   default_category="company-job", section="jobs", description="desc",
                   application_deadline=deadline, posted_date=posted)
    return db.insert_item(conn, item, url, db.now_iso())


class _FakeMatchProvider(LLMProvider):
    """Returns a canned raw LLM reply (a dict) without a network call — the jobmatch test seam."""

    def __init__(self, result):
        self.name = "fake"
        self.model = "m"
        self.api_key = "k"
        self._client = None
        self._owns_client = False
        self._result = result
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        return self._result

    def close(self):
        pass


# ── deterministic eligibility gate ───────────────────────────────────────────────────────

@pytest.mark.parametrize("title", [
    "Senior Software Engineer",
    "Sr. Backend Developer",
    "Lead Data Scientist",
    "Principal ML Engineer",
    "Staff Software Engineer",
    "Engineering Director",
    "Head of Product",
    "Software Architect",
    "VP of Engineering",
])
def test_job_ineligible_drops_senior_titles(title):
    drop, reason = jobfilter.job_ineligible(title)
    assert drop is True and reason == "senior-title"


@pytest.mark.parametrize("title,desc", [
    ("Software Engineer", "We require 5+ years of experience."),
    ("Backend Developer", "Minimum 3 years in Python."),
    ("Data Engineer", "10 years of data engineering."),
    ("Data Platform Engineer", "8+ years building pipelines."),  # no senior word; the years floor drops it
])
def test_job_ineligible_drops_experience_floor(title, desc):
    drop, reason = jobfilter.job_ineligible(title, desc)
    assert drop is True and reason == "experience-floor"


@pytest.mark.parametrize("title", [
    "SDE Intern",
    "Graduate Engineer Trainee",
    "New Grad Software Engineer",
    "Software Developer",
    "Associate Product Manager",        # "manager" is deliberately NOT a senior word
    "Associate Product Manager",        # entry-level manager path → kept (Wave 10 drops other managers)
    "Data Science Intern (2027 batch)",  # a year that is not an experience floor
    "Junior Backend Developer",
])
def test_job_ineligible_keeps_new_grad_and_intern(title):
    drop, reason = jobfilter.job_ineligible(title)
    assert drop is False and reason == ""


# ── ATS parse (pure, no network) ─────────────────────────────────────────────────────────

def test_greenhouse_parse_one_maps_apply_url_company_location():
    raw = {
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/123",
        "title": "Software Engineer, New Grad",
        "content": "<p>Join our team. Work on Python services.</p>",
        "company_name": "Acme Inc",
        "location": {"name": "Bengaluru, India"},
        "updated_at": "2026-08-01T12:00:00Z",
    }
    item = GreenhouseSource(client=object())._parse_one(raw, "acme")

    assert item is not None
    assert GreenhouseSource.section == "jobs"   # the pipeline stamps this onto the item at fetch
    assert item.default_category == "company-job"
    assert item.canonical_url == "https://boards.greenhouse.io/acme/jobs/123"
    assert item.source_url == item.canonical_url        # the direct apply link
    assert item.company == "Acme Inc"
    assert item.location == "Bengaluru, India"
    assert item.title == "Software Engineer, New Grad"
    assert item.posted_date == "2026-08-01"
    assert item.description and "Python" in item.description
    assert item.reward_amount is None and item.reward_rank == 0   # a wage is never an earnable reward


def test_lever_parse_one_uses_slug_company_and_workplace():
    raw = {
        "hostedUrl": "https://jobs.lever.co/acme-corp/abc-123",
        "text": "Backend Engineering Intern",
        "categories": {"location": "Remote - India", "commitment": "Internship", "team": "Platform"},
        "workplaceType": "remote",
        "descriptionPlain": "Build APIs with Python and Postgres.",
        "createdAt": 1704067200000,   # ms → 2024-01-01
    }
    item = LeverSource(client=object())._parse_one(raw, "acme-corp")

    assert item is not None
    assert LeverSource.section == "jobs"        # the pipeline stamps this onto the item at fetch
    assert item.canonical_url == "https://jobs.lever.co/acme-corp/abc-123"
    assert item.company == "Acme Corp"          # slug fallback (Lever gives no company field)
    assert item.location == "Remote - India"
    assert item.work_mode == "remote"
    assert item.title == "Backend Engineering Intern"
    assert item.posted_date == "2024-01-01"
    assert item.description and "Python" in item.description
    assert item.reward_amount is None and item.reward_rank == 0


# ── Obscura job scrapers: off by default, self-skip ──────────────────────────────────────

def test_jobscrapers_skip_when_disabled(monkeypatch):
    """JOB_SCRAPERS_ENABLED=false → each yields nothing and never renders (the default state)."""
    monkeypatch.setattr(jobscrape, "settings", SimpleNamespace(job_scrapers_enabled=False))
    monkeypatch.setattr(jobscrape.headless, "render", _boom_render)
    for cls in (NaukriSource, WellfoundSource, CutshortSource, IndeedSource):
        assert list(cls().fetch()) == []


def test_jobscrapers_skip_when_binary_absent(monkeypatch):
    """Enabled but no Obscura binary → self-skip cleanly (fail-soft, no dead links)."""
    monkeypatch.setattr(jobscrape, "settings", SimpleNamespace(
        job_scrapers_enabled=True, job_scrape_queries=["software engineer intern"],
        job_scrape_max_per_query=10))
    monkeypatch.setattr(jobscrape.headless, "is_available", lambda: False)
    monkeypatch.setattr(jobscrape.headless, "render", _boom_render)
    for cls in (NaukriSource, WellfoundSource, CutshortSource, IndeedSource):
        assert list(cls().fetch()) == []


# ── pipeline jobs-branch: bypass Ideas gates, drop expired/senior ────────────────────────

def test_pipeline_jobs_branch_keeps_relevance0_drops_expired_and_senior(tmp_path, monkeypatch):
    """A plain job scores relevance 0 in the Ideas classifier — the Ideas gates would drop it, so the
    jobs-branch keeps it on section alone; only an expired deadline or a senior title is dropped.
    The same bland listing on an Ideas source IS dropped (relevance floor) — the reason jobs branch."""
    dbfile = tmp_path / "wave7.db"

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

    bland = ("We are hiring a software engineer to join our product team. You will write and review "
             "code, ship features, and collaborate with colleagues on our web application.")

    jobs = pipeline_fake_source("fake_jobs", "jobs", [
        _job("fake_jobs", "https://j.test/newgrad", "Software Engineer, New Grad", bland),
        _job("fake_jobs", "https://j.test/senior", "Senior Software Engineer", bland),
        _job("fake_jobs", "https://j.test/expired", "Graduate Engineer", bland, deadline="2020-01-01"),
        _job("fake_jobs", "https://j.test/future", "SDE Intern", bland, deadline="2099-12-31"),
    ])
    ideas = pipeline_fake_source("fake_ideas", "ideas", [
        _item("fake_ideas", "https://i.test/eng", "Software Engineer", bland),
    ])

    # The bland listing really does score below the relevance floor (why jobs need the bypass).
    probe = _item("probe", "https://p.test", "Software Engineer, New Grad", bland)
    classify.enrich(probe)
    assert probe.relevance < 1

    stats = pipeline.run([jobs, ideas])

    c = sqlite3.connect(dbfile)
    c.row_factory = sqlite3.Row
    rows = {r["title"]: r["section"] for r in c.execute("SELECT title, section FROM items")}
    c.close()

    assert rows == {
        "Software Engineer, New Grad": "jobs",   # relevance-0 job KEPT (Ideas gates bypassed)
        "SDE Intern": "jobs",                    # future deadline KEPT
    }
    assert "Senior Software Engineer" not in rows   # senior title dropped
    assert "Graduate Engineer" not in rows          # expired deadline dropped
    assert "Software Engineer" not in rows          # the Ideas copy: relevance 0 → dropped
    assert stats["fetched"] == 5
    assert stats["skipped"] == 3                    # senior + expired + the Ideas relevance drop


def pipeline_fake_source(name, section, items):
    """A minimal pipeline Source with canned items (section is stamped by _drain_source)."""
    from app.sources.base import Source

    class _FakeSource(Source):
        def __init__(self):
            self.name = name
            self.section = section

        def fetch(self):
            yield from items

    return _FakeSource()


# ── profile: save → get round-trip ────────────────────────────────────────────────────────

def test_profile_save_and_get_round_trip(conn):
    db.save_profile(conn, resume_text="Python, FastAPI, SQL. Built a market radar.",
                    grad_year=2027, work_mode_pref="remote-only", locations="Bengaluru, Remote")
    conn.commit()
    got = db.get_profile(conn)
    assert got["resume_text"].startswith("Python")
    assert got["grad_year"] == 2027
    assert got["work_mode_pref"] == "remote-only"
    assert got["locations"] == "Bengaluru, Remote"
    assert got["has_resume"] is True
    assert got["updated_at"]

    # A partial update (None = leave as is) must not wipe the résumé or the other fields.
    db.save_profile(conn, work_mode_pref="any")
    conn.commit()
    got2 = db.get_profile(conn)
    assert got2["work_mode_pref"] == "any"
    assert got2["resume_text"].startswith("Python")   # unchanged
    assert got2["grad_year"] == 2027                   # unchanged


# ── jobmatch: injected provider writes the columns + blob ────────────────────────────────

def test_jobmatcher_writes_columns_and_blob(conn):
    job = RawItem(source_name="greenhouse", source_url="https://g/j1", canonical_url="https://g/j1",
                  title="Software Engineer Intern", default_category="company-job", section="jobs",
                  description="Build Python services and REST APIs.", company="Acme Inc",
                  location="Remote - India", posted_date="2026-08-10")
    job_id = db.insert_item(conn, job, job.canonical_url, db.now_iso())
    conn.commit()

    canned = {
        "eligible": True,
        "reason": "Strong fit for a 2027 CS new-grad.",
        "role_type": "internship",
        "experience_required_years": 0,
        "work_mode": "remote",
        "company_tier": "startup",
        "match_score": 85,
        "match_tier": "good",                 # the model's own label is overridden by the score
        "matched_skills": ["Python", "REST"],
        "skill_gaps": ["Kubernetes"],
        "application_deadline": "2027-06-30",
        "timing_note": "Open now; hiring for the 2027 batch.",
        "salary": {"amount": 60000, "currency": "USD", "period": "year"},
    }
    profile = {"resume_text": "Python, FastAPI, SQL", "grad_year": 2027,
               "work_mode_pref": "remote-preferred", "locations": "India, Remote",
               "has_resume": True}
    provider = _FakeMatchProvider(canned)

    stats = JobMatcher(conn, provider, profile=profile).run(limit=10)

    assert stats == {"matched": 1, "failed": 0, "candidates": 1,
                     "disabled": False, "has_resume": True}
    assert provider.calls == 1

    row = conn.execute(
        "SELECT is_opportunity, match_tier, match_score, role_type, experience_required_years, "
        "company_tier, work_mode, application_deadline, valuation_amount, valuation_currency, "
        "reward_amount, reward_rank, analysis_json, analyzed_at FROM items WHERE id = ?",
        (job_id,),
    ).fetchone()

    assert row["is_opportunity"] == 1                  # eligible reuses is_opportunity as the gate
    assert row["match_tier"] == "strong"               # 85 → strong (derived from the score)
    assert row["match_score"] == 85.0
    assert row["role_type"] == "internship"
    assert row["experience_required_years"] == 0.0
    assert row["company_tier"] == "startup"
    assert row["work_mode"] == "remote"
    assert row["application_deadline"] == "2027-06-30"
    assert row["valuation_amount"] == 60000.0          # salary rides valuation…
    assert row["valuation_currency"] == "USD"
    assert row["reward_amount"] is None and row["reward_rank"] == 0   # …never an earnable reward
    assert row["analyzed_at"]

    blob = json.loads(row["analysis_json"])
    assert blob["matched_skills"] == ["Python", "REST"]
    assert blob["skill_gaps"] == ["Kubernetes"]
    assert blob["timing_note"].startswith("Open now")


def test_jobmatcher_disabled_without_provider_leaves_row_untouched(conn):
    """No provider (no LLM key) → run() no-ops with disabled=True; the row is never modified, so a
    fresh scan still shows the listing unrated (eligibility pre-filtering already ran at ingest)."""
    job = RawItem(source_name="greenhouse", source_url="https://g/j2", canonical_url="https://g/j2",
                  title="New Grad Engineer", default_category="company-job", section="jobs",
                  description="desc")
    jid = db.insert_item(conn, job, job.canonical_url, db.now_iso())
    conn.commit()

    stats = JobMatcher(conn, None, profile={}).run(limit=10)
    assert stats["disabled"] is True and stats["matched"] == 0

    row = conn.execute("SELECT is_opportunity, analyzed_at, match_score FROM items WHERE id = ?",
                       (jid,)).fetchone()
    assert row["is_opportunity"] is None and row["analyzed_at"] is None and row["match_score"] is None


# ── scoring isolation: analyzed_items excludes jobs ──────────────────────────────────────

def test_analyzed_items_excludes_jobs_by_default(conn):
    """scoring.rescore()/recommend read analyzed_items, which excludes jobs by default so a job
    never gets a bogus opportunity_score or lands in a build bucket. exclude_sections=() shows both."""
    idea = RawItem(source_name="hackernews", source_url="https://h/1", canonical_url="https://h/1",
                   title="Build an AI automation tool", default_category="opensource",
                   section="ideas", description="A reusable AI automation workflow.")
    idea_id = db.insert_item(conn, idea, idea.canonical_url, db.now_iso())
    db.save_analysis(conn, idea_id, problem="Build X", est_hours=3.0, difficulty="medium",
                     analysis_json="{}", is_opportunity=True)

    job = RawItem(source_name="greenhouse", source_url="https://g/1", canonical_url="https://g/1",
                  title="New Grad Software Engineer", default_category="company-job",
                  section="jobs", description="desc")
    job_id = db.insert_item(conn, job, job.canonical_url, db.now_iso())
    db.save_jobmatch(conn, job_id, eligible=True, match_tier="good", match_score=70.0,
                     role_type="new-grad", experience_required_years=0.0, company_tier="big",
                     analysis_json="{}")
    conn.commit()

    default_ids = [r["id"] for r in db.analyzed_items(conn)]
    assert idea_id in default_ids
    assert job_id not in default_ids            # jobs are excluded from scoring/recommend

    both_ids = [r["id"] for r in db.analyzed_items(conn, exclude_sections=())]
    assert idea_id in both_ids and job_id in both_ids   # the section filter is the only difference


# ── list_jobs: match ordering + eligible_only / include_expired + facets ─────────────────

def test_list_jobs_orders_by_match_and_honors_filters(conn):
    a = _insert_job(conn, "https://j/a", "Strong Match Intern")
    b = _insert_job(conn, "https://j/b", "Medium Match Intern")
    c = _insert_job(conn, "https://j/c", "Unrated Intern")                       # never matched
    d = _insert_job(conn, "https://j/d", "Ineligible Role")
    e = _insert_job(conn, "https://j/e", "Expired Intern", deadline="2020-01-01")

    db.save_jobmatch(conn, a, eligible=True, match_tier="strong", match_score=90.0,
                     role_type="internship", experience_required_years=0.0, company_tier="big",
                     analysis_json="{}")
    db.save_jobmatch(conn, b, eligible=True, match_tier="medium", match_score=50.0,
                     role_type="internship", experience_required_years=0.0, company_tier="startup",
                     analysis_json="{}")
    db.save_jobmatch(conn, d, eligible=False, match_tier="weak", match_score=30.0,
                     role_type="full-time", experience_required_years=0.0, company_tier="mid",
                     analysis_json="{}")
    db.save_jobmatch(conn, e, eligible=True, match_tier="good", match_score=70.0,
                     role_type="internship", experience_required_years=0.0, company_tier="big",
                     analysis_json="{}")
    conn.commit()

    today = "2026-08-31"

    # Default: eligible first, best match first (a=90 > b=50), then the unrated NULL (c) last;
    # d hidden (ineligible), e hidden (expired).
    default = [r["id"] for r in db.list_jobs(conn, today=today)]
    assert default == [a, b, c]

    # A match_tier filter narrows to the one strong match.
    assert [r["id"] for r in db.list_jobs(conn, match_tier="strong", today=today)] == [a]

    # eligible_only=False surfaces the ineligible d; include_expired surfaces the expired e.
    allrows = db.list_jobs(conn, eligible_only=False, include_expired=True, today=today)
    assert {r["id"] for r in allrows} == {a, b, c, d, e}

    # Facets are scoped like the default view (open, non-expired): a,b eligible; c unrated;
    # d ineligible; e excluded (expired). Role tallies count only rated, non-expired rows.
    facets = db.job_facets(conn, today=today)
    assert facets["eligible"] == 2 and facets["unrated"] == 1 and facets["ineligible"] == 1
    assert facets["total"] == 4                              # a, b, c, d (e expired → excluded)
    assert facets["role_types"].get("internship") == 2      # a + b (e excluded)
    assert facets["role_types"].get("full-time") == 1       # d


# ── Wave 7.1: location as a ranking / label / score signal (never a hide gate) ────────────

@pytest.mark.parametrize("location,work_mode,rank,label", [
    ("Bengaluru, India", None, 0, "india"),
    ("Mumbai", "onsite", 0, "india"),          # an India onsite role still ranks top
    ("Gurugram, HR", "hybrid", 0, "india"),
    ("Bengaluru, India", "remote", 0, "india"),  # India wins over remote when both apply
    ("Remote", "remote", 0, "remote"),          # remote-workable from India ranks top too
    (None, "remote", 0, "remote"),
    ("San Francisco, CA", "onsite", 1, "foreign"),
    ("London, UK", None, 1, "foreign"),
    ("Indiana, USA", "onsite", 1, "foreign"),   # word-boundary keeps "Indiana" from matching India
    (None, None, 1, "foreign"),
])
def test_location_rank_and_label(location, work_mode, rank, label):
    assert location_rank(location, work_mode) == rank
    assert location_label(location, work_mode) == label


def test_location_is_india_matches_cities_not_substrings():
    assert location_is_india("Hyderabad, Telangana") is True
    assert location_is_india("India") is True
    assert location_is_india("Bharat") is True
    assert location_is_india("Indiana") is False       # NOT India
    assert location_is_india("Indianapolis") is False
    assert location_is_india(None) is False
    assert location_is_india("Remote — US only") is False   # "remote" is a work_mode signal, not India


def test_list_jobs_ranks_india_and_remote_before_higher_scored_foreign(conn):
    """The Wave 7.1 fix: a Redmond/onsite-abroad role that scores HIGH on skills must still sort
    BELOW India + remote-workable roles (the user's 'show all, rank India first' policy). Location is
    a ranking signal in list_jobs — foreign roles are ranked down, never hidden."""
    def _rated(url, title, *, score, location=None, work_mode=None, eligible=True, tier="good"):
        item = RawItem(source_name="greenhouse", source_url=url, canonical_url=url, title=title,
                       default_category="company-job", section="jobs", description="desc",
                       location=location, work_mode=work_mode, posted_date="2026-08-01")
        jid = db.insert_item(conn, item, url, db.now_iso())
        db.save_jobmatch(conn, jid, eligible=eligible, match_tier=tier, match_score=score,
                         role_type="internship", experience_required_years=0.0, company_tier="mid",
                         analysis_json="{}")   # work_mode omitted → COALESCE keeps the ingest value
        return jid

    foreign_strong = _rated("https://j/f", "Onsite SWE Intern", score=90.0,
                            location="San Francisco, CA", work_mode="onsite")
    india_weak = _rated("https://j/i", "India SDE Intern", score=40.0,
                        location="Bengaluru, India", work_mode="onsite")
    remote_mid = _rated("https://j/r", "Remote Intern", score=55.0,
                        location="Remote", work_mode="remote")
    conn.commit()

    order = [r["id"] for r in db.list_jobs(conn, today="2026-08-31")]

    # India + remote first (best match within that group: remote 55 > india 40); the 90-score
    # foreign role is shown but LAST.
    assert order == [remote_mid, india_weak, foreign_strong]
    assert order[-1] == foreign_strong                        # highest score, still ranked last
    assert order.index(india_weak) < order.index(foreign_strong)


def test_coerce_match_carries_location_fit_and_never_flips_eligible():
    """location_fit round-trips into the match dict (for the card badge + score), but a 'foreign'
    location NEVER makes a role ineligible — eligibility is about experience/seniority/batch only."""
    m = _coerce_match({"eligible": True, "match_score": 30,
                       "location_fit": "foreign", "reason": "onsite in the US"})
    assert m["location_fit"] == "foreign"
    assert m["eligible"] is True                              # location must not gate eligibility

    assert _coerce_match({"eligible": True, "match_score": 80,
                          "location_fit": "India"})["location_fit"] == "india"   # normalized
    assert _coerce_match({"eligible": True, "match_score": 80})["location_fit"] is None
    assert _coerce_match({"eligible": True, "match_score": 80,
                          "location_fit": "mars"})["location_fit"] is None       # invalid → None
