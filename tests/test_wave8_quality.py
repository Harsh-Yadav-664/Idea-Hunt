"""Wave 8 — free/deterministic quality layer: jobs scam + batch gates, job-over-internship ranking,
smart location filter, résumé prescore, unpaid-GitHub gate, shared scan caps. Fully offline."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from app import classify, db, jobquality, scan
from app.models import RawItem


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    yield c
    c.close()


@pytest.mark.parametrize("text", [
    "Pay a registration fee of Rs 999 to confirm your seat",
    "Refundable security deposit required before joining",
    "Apply on WhatsApp only - guaranteed placement",
    "Earn Rs 5000 per day working from home, no interview",
    "Send your resume to hr.recruit@gmail.com to apply",
])
def test_scam_check_drops_fraud_shapes(text):
    assert jobquality.scam_check("Software Intern", text)[0] is True


@pytest.mark.parametrize("text", [
    "No application fee. Apply through our careers page.",
    "We offer a joining bonus and relocation support.",
    "Build REST APIs in Python. Free of charge lunch on Fridays.",
])
def test_scam_check_keeps_real_postings(text):
    assert jobquality.scam_check("Backend Engineer", text) == (False, "")


def test_batch_check_only_flags_explicit_mismatch():
    assert jobquality.batch_check("SDE", "Open to 2024 and 2025 batch graduates", 2027)[0] is True
    assert jobquality.batch_check("SDE", "Hiring 2026/2027 batch", 2027)[0] is False
    assert jobquality.batch_check("SDE", "Batch 2025-2027 eligible", 2027)[0] is False
    assert jobquality.batch_check("SDE", "Freshers welcome, 0-1 years", 2027)[0] is False


def test_full_time_outranks_internship_at_equal_fit():
    assert jobquality.rank_adjust("full-time") > jobquality.rank_adjust("internship")
    assert jobquality.rank_adjust(None, "Data Science Intern") == 0
    assert jobquality.rank_adjust(None, "Graduate Engineer") > 0


def test_prescore_rewards_resume_skill_overlap():
    resume = "Python, PyTorch, machine learning, FastAPI, Docker projects"
    hit = jobquality.prescore("ML Engineer", "python pytorch machine learning docker", resume)
    miss = jobquality.prescore("Android Dev", "kotlin android swift", resume)
    assert hit > miss
    assert jobquality.prescore("x", "y", "") == 40  # no résumé → neutral


def _job(conn, url, title, *, location, work_mode, score=None, role_type="full-time"):
    item = RawItem(source_name="greenhouse", source_url=url, canonical_url=url, title=title,
                   default_category="company-job", section="jobs", description="python",
                   location=location, work_mode=work_mode, posted_date="2026-09-10")
    jid = db.insert_item(conn, item, url, db.now_iso())
    if score is not None:
        db.save_jobmatch(conn, jid, eligible=True, match_tier="good", match_score=score,
                         role_type=role_type, experience_required_years=0.0,
                         company_tier="mid", analysis_json="{}")
    return jid


def test_smart_location_caps_foreign_and_filters_narrow(conn, monkeypatch):
    monkeypatch.setattr(db, "get_foreign_cap", lambda: 1)
    india = _job(conn, "https://j/1", "SDE", location="Pune, India", work_mode="onsite", score=60)
    f1 = _job(conn, "https://j/2", "SWE", location="Austin, TX", work_mode="onsite", score=90)
    f2 = _job(conn, "https://j/3", "SWE 2", location="Berlin", work_mode="onsite", score=85)
    conn.commit()
    smart = [r["id"] for r in db.list_jobs(conn, today="2026-09-20")]
    assert smart == [india, f1]                       # India first, foreign capped at 1
    intl = {r["id"] for r in db.list_jobs(conn, today="2026-09-20", location="international")}
    assert intl == {f1, f2}                           # choosing International reveals all of them
    assert {r["id"] for r in db.list_jobs(conn, today="2026-09-20", location="india")} == {india}
    assert len(db.list_jobs(conn, today="2026-09-20", location="all")) == 3


def test_job_beats_internship_within_same_location_group(conn):
    intern = _job(conn, "https://j/a", "SDE Intern", location="Pune, India", work_mode="onsite",
                  score=62, role_type="internship")
    fulltime = _job(conn, "https://j/b", "SDE", location="Pune, India", work_mode="onsite",
                    score=58, role_type="full-time")
    conn.commit()
    assert [r["id"] for r in db.list_jobs(conn, today="2026-09-20")] == [fulltime, intern]


def test_unpaid_github_gate():
    def gh(**kw):
        return RawItem(source_name="github", source_url="u", canonical_url="u", title="t",
                       default_category="opensource", **kw)
    assert classify.is_unpaid_github(gh(raw_tags=["help wanted"])) is True
    assert classify.is_unpaid_github(gh(raw_tags=["bounty"])) is False
    assert classify.is_unpaid_github(gh(reward_amount=100.0)) is False


def test_scan_caps_overfetch_and_ceiling(monkeypatch):
    monkeypatch.setattr(scan, "settings", SimpleNamespace(
        scan_item_cap=20, scan_overfetch_factor=3, llm_analyze_max_ceiling=50))
    assert scan.caps() == (20, 60, 50)
    assert scan.caps(10) == (10, 30, 30)
