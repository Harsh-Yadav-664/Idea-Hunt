"""Wave 8 India job sources (Internshala HTML, Unstop JSON) + cross-source dedup + job tracking.
Offline: parsers run on small fixtures shaped like the real pages/API (captured 2026-09-20)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from app import db, jobquality
from app.models import RawItem
from app.sources import internshala, unstop

_CARD = """
<div class="container-fluid individual_internship logged_out_jd_summary" id="individual_internship_1"
     data-href='/job/detail/fresher-ml-engineer-job-in-pune-at-acme1789'>
  <h2 class="job-internship-name"><a class="job-title-href" id="job_title" href="/x">ML Engineer</a></h2>
  <p class="company-name">ACME AI PRIVATE LIMITED</p>
  <p class="row-1-item  locations"><span><a>Pune</a>, <a>Mumbai</a></span></p>
  <div class="row-1-item"><span class="desktop">₹ 6,00,000 - 8,00,000 /year</span></div>
  <div class="row-1-item">No experience required</div>
  <div class="color-labels"><div class="status-info"><i class="ic"></i><span>3 days ago</span></div></div>
  <div class="text">Build and ship machine learning models in Python.</div>
</div>
<div class="container-fluid individual_internship" id="individual_internship_2"
     data-href='/internship/detail/software-testing-internship-at-beta1790'>
  <h2 class="job-internship-name"><a class="job-title-href" href="/y">Software Testing</a></h2>
  <p class="company-name">Beta Labs</p>
  <div class="row-1-item locations"><span><a>Work From Home</a></span></div>
  <div class="row-1-item"><span class="desktop">₹ 10,000 - 20,000 /month</span></div>
</div>
"""


def test_internshala_parses_job_and_internship_cards():
    today = datetime(2026, 9, 20, tzinfo=timezone.utc)
    job = internshala.parse_cards(_CARD, internship=False, today=today)
    assert len(job) == 2
    a = job[0]
    assert a.title == "ML Engineer" and a.company == "ACME AI PRIVATE LIMITED"
    assert a.location == "Pune, Mumbai" and a.work_mode == "onsite"
    assert a.valuation_amount == 600000.0 and a.reward_amount is None and a.reward_rank == 0
    assert a.posted_date == "2026-09-17" and a.canonical_url.startswith("https://internshala.com/job/detail/")
    b = internshala.parse_cards(_CARD, internship=True, today=today)[1]
    assert b.title == "Software Testing (Internship)" and b.work_mode == "remote"
    assert jobquality.role_kind(b.title) == "internship"


def _unstop_raw(**over):
    raw = {
        "title": "Data Analyst", "seo_url": "https://unstop.com/jobs/data-analyst-1",
        "organisation": {"name": "Gamma Corp"},
        "filters": [{"name": "Fresher"}],
        "required_skills": [{"skill": "SQL"}, {"skill": "Tableau"}],
        "jobDetail": {"locations": ["Bangalore"], "type": "in_office", "min_salary": 400000,
                      "currency": "fa-rupee", "show_salary": 1, "not_disclosed": False, "pay_in": "annually"},
        "regnRequirements": {"start_regn_dt": "2026-09-10T00:00:00+05:30",
                             "end_regn_dt": "2026-10-05T00:00:00+05:30"},
        "details": "<p>Analyse data with SQL.</p>",
    }
    raw.update(over)
    return raw


def test_unstop_keeps_fresher_tech_and_maps_fields():
    it = unstop.to_item(_unstop_raw(), "jobs")
    assert it.company == "Gamma Corp" and it.location == "Bangalore" and it.work_mode == "onsite"
    assert it.application_deadline == "2026-10-05" and it.posted_date == "2026-09-10"
    assert it.valuation_amount == 400000.0 and it.valuation_currency == "INR" and it.reward_amount is None


def test_unstop_drops_experienced_only_and_non_tech():
    assert unstop.to_item(_unstop_raw(filters=[{"name": "Experienced Professionals"}]), "jobs") is None
    assert unstop.to_item(_unstop_raw(title="Clinical Assistant", required_skills=[{"skill": "Patient Care"}]),
                          "jobs") is None
    intern = unstop.to_item(_unstop_raw(title="Software Developer"), "internships")
    assert intern.title == "Software Developer (Internship)"


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    yield c
    c.close()


def _job(conn, url, title, company, *, location="Pune, India", work_mode="onsite", score=None, source="x"):
    item = RawItem(source_name=source, source_url=url, canonical_url=url, title=title,
                   default_category="company-job", section="jobs", description="python",
                   company=company, location=location, work_mode=work_mode, posted_date="2026-09-15")
    jid = db.insert_item(conn, item, url, db.now_iso())
    if score is not None:
        db.save_jobmatch(conn, jid, eligible=True, match_tier="good", match_score=score,
                         role_type="full-time", experience_required_years=0.0, company_tier="mid",
                         analysis_json="{}")
    return jid


def test_same_job_on_two_boards_collapses_with_alternates(conn):
    a = _job(conn, "https://a/1", "Analyst, Big Data - Pune", "Acme Pvt Ltd", score=70)
    b = _job(conn, "https://b/1", "Analyst, Big Data (Bengaluru)", "ACME Private Limited",
             location="Bengaluru, India")
    other = _job(conn, "https://a/2", "Backend Engineer", "Acme Pvt Ltd", score=50)
    conn.commit()
    rows, alts = db.list_jobs_with_alts(conn, today="2026-09-20")
    ids = [r["id"] for r in rows]
    assert ids == [a, other] and b not in ids
    assert [x["id"] for x in alts[a]] == [b]
    assert db.job_facets(conn, today="2026-09-20")["total"] == 2


def test_india_and_foreign_twins_do_not_swallow_each_other(conn):
    india = _job(conn, "https://a/1", "SDE", "Acme", score=60)
    foreign = _job(conn, "https://b/1", "SDE", "Acme", location="Austin, TX", score=80)
    conn.commit()
    ids = {r["id"] for r in db.list_jobs(conn, today="2026-09-20", location="all")}
    assert ids == {india, foreign}


def test_applied_status_valid_and_ignored_hidden_by_default(conn):
    j1 = _job(conn, "https://a/1", "SDE", "Acme", score=60)
    j2 = _job(conn, "https://a/2", "SRE", "Beta", score=55)
    conn.commit()
    assert db.set_personal_status(conn, j1, "applied") is True
    assert db.set_personal_status(conn, j2, "ignored") is True
    conn.commit()
    shown = [r["id"] for r in db.list_jobs(conn, today="2026-09-20")]
    assert shown == [j1]
    both = {r["id"] for r in db.list_jobs(conn, today="2026-09-20", include_ignored=True)}
    assert both == {j1, j2}
