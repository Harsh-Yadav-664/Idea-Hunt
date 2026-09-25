"""Wave 10 — legit-only Ideas (kinds, bounty trust, TrustMRR / YC RFS) and the Jobs overhaul (priority
ranking, non-CS filter, Jobs vs Internships, big-company sources, remote region checks, Claude adapter).
Fully offline; fixtures mirror the real responses captured 2026-09-26."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timezone

import pytest

from app import db, ideaquality, jobfilter, jobquality, jobrank
from app.llm.anthropic import AnthropicProvider
from app.llm.base import LLMError
from app.models import RawItem
from app.sources import amazon, google_careers, indeed_api, simplify, trustmrr, workday, yc_rfs
from app.sources._jobutil import location_label, remote_region_locked
from app.sources.remoteboards import WeWorkRemotelySource, region_ok


def _idea(source, title, desc="", **kw):
    return RawItem(source_name=source, source_url="u", canonical_url="u", title=title,
                   default_category=kw.pop("default_category", "freelance-gig"), description=desc, **kw)


# ── Ideas: legitimacy kinds ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("item,kind", [
    (_idea("reddit", "[OFFER] I'm available: Web Designer/Developer. Wordpress"), None),
    (_idea("reddit", "[Offer] fixed 250€ for a 3-5 page website"), None),
    (_idea("reddit", "[task] $2 for original Bacon memes", valuation_amount=2.0, valuation_currency="USD"), None),
    (_idea("reddit", "[TASK] Virtual Assistant: Instagram Content Curator"), None),
    (_idea("reddit", "[task] AI developer needed to give feedback on SAAS product"), None),
    (_idea("reddit", "I wanted to watch a neural network learn [P]", "I built an interactive tool"), None),
    (_idea("reddit", "These were not rogue AI escapes [N]"), None),
    (_idea("reddit", "[Task] Looking for someone to build a bot that works with discord",
           valuation_amount=40.0, valuation_currency="USD", signals=["build_request"]), "paid_task"),
    (_idea("reddit", "Is there a tool that turns invoices into a Google Sheet automatically?"), "demand"),
    (_idea("reddit", "I built a Chrome extension for recruiters", "We hit $4k MRR last month"), "product"),
    (_idea("hackernews", "Show HN: Dbmask – mask data in SQL databases", raw_tags=["show_hn"]), "product"),
    (_idea("hackernews", "Ask HN: Do you route only certain websites through a VPN?", raw_tags=["ask_hn"]), None),
    (_idea("hackernews", "Anthropic disabled my account", raw_tags=["story"]), None),
    (_idea("github", "Bounty: hunt bugs across the framework", raw_tags=["bounty"]), None),
    (_idea("github", "[Bounty $3000] Fix LayerNorm", "原始链接 / Source URL https://github.com/x/y",
           valuation_amount=3000.0, raw_tags=["bounty"]), None),
    (_idea("github", "Add SSO", reward_amount=250.0, reward_currency="USD", raw_tags=["💎 Bounty"]), "paid_task"),
    (_idea("freelancer", "Onboard 1,000 India based YouTube Creators", reward_amount=52.0,
           raw_tags=["Internet Marketing"]), None),
    (_idea("freelancer", "Automated Python Scraper", reward_amount=260.0, raw_tags=["Python", "Web Scraping"]),
     "paid_task"),
    (_idea("trustmrr", "Draftly: build a website from one prompt", default_category="showcase"), "product"),
    (_idea("yc_rfs", "YC wants startups for: Self-Maintaining APIs"), "demand"),
])
def test_idea_kind(item, kind):
    assert ideaquality.idea_kind(item) == kind


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    yield c
    c.close()


def _store(conn, source, title, desc="", **kw):
    it = _idea(source, title, desc, **kw)
    it.source_url = it.canonical_url = f"https://x/{abs(hash(title))}"
    it.section = kw.get("section", "ideas")
    iid = db.insert_item(conn, it, it.canonical_url, db.now_iso())
    conn.execute("INSERT INTO item_sources (item_id, source_name, source_url, fetched_at) VALUES (?, ?, ?, ?)",
                 (iid, source, it.canonical_url, db.now_iso()))
    return iid


def test_reclassify_hides_kindless_rows_and_kind_filter(conn):
    junk = _store(conn, "reddit", "[OFFER] I will design your logo")
    ask = _store(conn, "reddit", "Is there a tool that syncs Notion to Google Sheets?")
    conn.commit()
    res = ideaquality.run_reclassify(conn)
    assert res["hidden"] == 1 and res["demand"] == 1
    shown = [r["id"] for r in db.list_items(conn, section="ideas")]
    assert shown == [ask] and junk not in shown
    assert [r["id"] for r in db.list_items(conn, section="ideas", kind="demand")] == [ask]
    assert db.facet_counts(conn, section="ideas")["kinds"]["demand"] == 1


# ── Ideas: new sources ───────────────────────────────────────────────────────────────────
def test_trustmrr_parses_rsc_payload_into_valuation_items():
    startups = [{"_id": "1", "name": "AppAlchemy", "slug": "appalchemy",
                 "description": "AI no-code builder that turns text into apps. More.",
                 "currentLast30DaysRevenue": 5820.55, "askingPrice": 27500, "growth30d": 36.2,
                 "profitMarginLast30Days": 90, "userCategory": "Artificial Intelligence",
                 "firstListedForSaleAt": "2026-09-11T11:24:25.318Z", "stealthMode": False},
                {"_id": "2", "name": "Tiny", "slug": "tiny", "currentLast30DaysRevenue": 20}]
    chunk = json.dumps('"children":["$","$L31",null,{"initialStartups":' + json.dumps(startups) + '}]')
    page = f'<script>self.__next_f.push([1,{chunk}])</script>'
    items = [trustmrr.to_item(s) for s in trustmrr.parse_startups(page)]
    kept = [i for i in items if i]
    assert len(kept) == 1
    it = kept[0]
    assert it.valuation_amount == 27500 and it.reward_amount is None
    assert "Verified revenue $5,821/month" in it.description and "growth +36%" in it.description
    assert it.canonical_url == "https://trustmrr.com/startup/appalchemy"
    assert ideaquality.idea_kind(it) == "product"


def test_yc_rfs_parses_sections():
    prose = "Using agents to build software is now cheap. " * 8
    page = ('<div id="a-cloud-for-small-software"><div class="border-t"><h3 class="x">A Cloud for Small Software'
            f'<span></span></h3><p>By</p><a>Pete</a> <a>Koomen</a><div class="prose prose-lg">{prose}</div></div></div>'
            '<div id="short"><div class="border-t"><h3>Programs</h3><div class="prose">tiny</div></div></div>')
    items = yc_rfs.parse(page)
    assert len(items) == 1
    assert items[0].canonical_url == "https://www.ycombinator.com/rfs?topic=a-cloud-for-small-software"
    assert items[0].title.endswith("A Cloud for Small Software")


# ── Jobs: filters ────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("title,non_tech", [
    ("Financial Analyst Intern", True), ("Account Executive, SaaS", True), ("HR Operations Specialist", True),
    ("Audio Rater - English", True), ("Data Center Technician (DCO)", True), ("Programming/AI/ML Mentor", True),
    ("Software Engineer", False), ("Data Analyst", False), ("Salesforce Developer", False),
    ("Machine Learning Engineer Intern", False), ("QA Engineer - Test Automation", False),
])
def test_non_tech_role(title, non_tech):
    assert jobquality.non_tech_role(title) is non_tech


@pytest.mark.parametrize("title,drop", [
    ("Engineering Manager, DevEx", True), ("Manager, Engineering (SRE)", True),
    ("Associate Product Manager", False), ("IN_RBAI_Senior Engineer", True), ("SDE Intern", False),
])
def test_manager_and_prefixed_senior_titles(title, drop):
    assert jobfilter.job_ineligible(title)[0] is drop


@pytest.mark.parametrize("loc,locked", [
    ("Remote in USA", True), ("Remote - US only", True), ("Remote (Canada)", True),
    ("Remote", False), ("Remote, Worldwide", False), ("Anywhere in the World", False), ("Remote (APAC)", False),
])
def test_remote_region_lock(loc, locked):
    assert remote_region_locked(loc) is locked
    assert location_label(loc, "remote") == ("foreign" if locked else "remote")


# ── Jobs: priority model ─────────────────────────────────────────────────────────────────
def test_company_package_grad_and_internship_signals():
    assert jobrank.company_tier("Amazon Development Centre (India) Pvt Ltd") == "big"
    assert jobrank.company_tier("Olam Agri") is None
    assert jobrank.company_tier("Acme", "Company size: 10,000+ employees") == "big"
    assert jobrank.package(1200000, "INR", "")[1] == "₹12 LPA"
    assert jobrank.package(25000, "INR", "stipend", internship=True)[1] == "₹25k/mo"
    assert jobrank.package(120000, "USD", "")[1] == "$120k/yr"
    assert jobrank.grad_fit("SDE", "Open to 2027 batch graduates", 2027) == "explicit"
    assert jobrank.grad_fit("Graduate Engineer Trainee", "", 2027) == "fresher"
    assert jobrank.grad_fit("Software Engineer", "3 years", 2027) == "unknown"
    sig = jobrank.internship_signals("SDE Intern", "6 month internship from January 2027 with PPO")
    assert sig["ppo"] and sig["winter"] and not sig["summer27"]
    assert jobrank.internship_signals("Intern - Summer 2027", "")["summer27"]


def _row(**kw):
    base = {"title": "Software Engineer", "description": "Python role for freshers", "company": "Acme",
            "posted_date": "2026-09-24", "first_seen_at": None, "match_score": None, "role_type": None,
            "company_tier": None, "valuation_amount": None, "valuation_currency": None, "sources": "greenhouse",
            "is_opportunity": None}
    base.update(kw)
    return base


PROFILE = {"grad_year": 2027, "resume_text": "", "preferred_roles": ""}
TODAY = date(2026, 9, 26)


def test_priority_prefers_fresh_big_well_paid_and_fulltime():
    fresh_big = jobrank.rank_job(_row(company="Google", valuation_amount=2_500_000, valuation_currency="INR"),
                                 PROFILE, TODAY)
    stale_small = jobrank.rank_job(_row(posted_date="2026-08-01", description="Company size: 10 employees"),
                                   PROFILE, TODAY)
    assert fresh_big["score"] > stale_small["score"]
    assert fresh_big["company_tier"] == "big" and fresh_big["pay_label"] == "₹25 LPA"
    job = jobrank.rank_job(_row(title="Backend Developer"), PROFILE, TODAY)
    intern = jobrank.rank_job(_row(title="Backend Developer Intern"), PROFILE, TODAY)
    assert job["score"] > intern["score"] and intern["internship"]


def test_ppo_winter_intern_beats_summer_and_unpaid():
    good = jobrank.rank_job(_row(title="SDE Intern", description="6-month internship Jan 2027, PPO for top performers",
                                 valuation_amount=40000, valuation_currency="INR"), PROFILE, TODAY)
    summer = jobrank.rank_job(_row(title="SDE Intern - Summer 2027", valuation_amount=40000,
                                   valuation_currency="INR"), PROFILE, TODAY)
    unpaid = jobrank.rank_job(_row(title="SDE Intern", description="Unpaid internship"), PROFILE, TODAY)
    assert good["ppo"] and good["winter"] and good["score"] > summer["score"] > unpaid["score"]


def _job(conn, url, title, *, posted="2026-09-24", deadline=None, company="Acme", location="Pune, India"):
    item = RawItem(source_name="greenhouse", source_url=url, canonical_url=url, title=title,
                   default_category="company-job", section="jobs", description="python",
                   company=company, location=location, work_mode="onsite", posted_date=posted,
                   application_deadline=deadline)
    return db.insert_item(conn, item, url, db.now_iso())


def test_list_jobs_kind_split_stale_hiding_and_sorts(conn):
    ft = _job(conn, "https://j/1", "Software Engineer", company="Google")
    it = _job(conn, "https://j/2", "SDE Intern")
    old = _job(conn, "https://j/3", "Backend Developer", posted="2026-06-01")
    old_open = _job(conn, "https://j/4", "Data Engineer", posted="2026-06-01", deadline="2026-10-30")
    new = _job(conn, "https://j/5", "Python Developer", posted="2026-09-26")
    conn.commit()
    jobs = [r["id"] for r in db.list_jobs(conn, today="2026-09-26", kind="jobs")]
    assert it not in jobs and old not in jobs          # internship split off; stale posting hidden
    assert old_open in jobs                             # stale but the deadline is still open
    assert [r["id"] for r in db.list_jobs(conn, today="2026-09-26", kind="internships")] == [it]
    assert db.list_jobs(conn, today="2026-09-26", kind="jobs", sort="newest")[0]["id"] == new
    assert db.list_jobs(conn, today="2026-09-26", kind="jobs", sort="company")[0]["id"] == ft
    assert {r["id"] for r in db.list_jobs(conn, today="2026-09-26", kind="all", company_tier="big")} == {ft}
    assert db.list_jobs(conn, today="2026-09-26", kind="jobs")[0]["rank"]["label"] in ("Top pick", "Strong", "Good", "Fair")


# ── Jobs: new source parsers ─────────────────────────────────────────────────────────────
def test_workday_posted_on_and_facet_lookup():
    now = datetime(2026, 9, 26, tzinfo=timezone.utc)
    assert workday.posted_on_to_date("Posted Today", now) == "2026-09-26"
    assert workday.posted_on_to_date("Posted Yesterday", now) == "2026-09-25"
    assert workday.posted_on_to_date("Posted 30+ Days Ago", now) == "2026-08-27"
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationCountry", "descriptor": "Country", "values": [
            {"descriptor": "United States", "id": "us1"}, {"descriptor": "India", "id": "in1"}]}]}]
    assert workday._find_facet(facets) == ("locationCountry", "in1")
    assert len(workday.parse_sites(workday.DEFAULT_SITES)) >= 30


def test_amazon_to_item_normalizes_company():
    it = amazon.to_item({"title": "SDE-1, Expansions", "job_path": "/en/jobs/1/sde-1", "company_name": "ADCI - Karnataka",
                         "normalized_location": "Bengaluru, Karnataka, IND", "posted_date": "September 18, 2026",
                         "basic_qualifications": "Bachelor's degree", "job_schedule_type": "full-time"})
    assert it.company == "Amazon" and it.posted_date == "2026-09-18"
    assert it.canonical_url == "https://www.amazon.jobs/en/jobs/1/sde-1"


def test_google_careers_parse_embedded_json():
    job = ["123", "Software Engineer II, Ads", "apply", [None, "<ul><li>Write code</li></ul>"],
           [None, "<li>Bachelor's degree</li>"], "x", None, "Google", "en-US",
           [["Bengaluru, Karnataka, India", ["addr"], "Bengaluru", "560038", "KA", "IN"]], [None, ""], [2],
           [1790318338, 0]]
    page = f"<script>AF_initDataCallback({{key: 'ds:1', hash: '2', data:{json.dumps([[job], None, 1])}, sideChannel: {{}}}});</script>"
    items, total = google_careers.parse(page)
    assert total == 1 and items[0].location == "Bengaluru, Karnataka, India"
    assert items[0].canonical_url.endswith("/123-software-engineer-ii-ads") and items[0].posted_date == "2026-09-25"


def test_indeed_to_item_reads_tags_size_and_pay():
    job = {"key": "abc", "title": "Trainee Software Engineer", "datePublished": 1790343052778,
           "description": {"html": "<p>Python freshers</p>"}, "location": {"formatted": {"long": "Jaipur, Rajasthan"}},
           "compensation": {"baseSalary": {"unitOfWork": "MONTH", "range": {"min": 15000, "max": 25000}},
                            "currencyCode": "INR"},
           "attributes": [{"label": "Fresher"}, {"label": "Full-time"}],
           "employer": {"name": "Kadel Labs", "dossier": {"employerDetails": {"employeesLocalizedLabel": "51 to 200"}}}}
    it = indeed_api.to_item(job)
    assert it.canonical_url == "https://in.indeed.com/viewjob?jk=abc" and it.valuation_amount == 20000
    assert "Company size: 51 to 200 employees" in it.description and "Fresher" in it.description
    assert jobrank.company_tier(it.company, it.description) == "small"


def test_simplify_keeps_open_roles_and_drops_impossible_ones():
    now = time.time()
    base = {"active": True, "category": "Software", "date_posted": now - 86400, "url": "https://x/1",
            "company_name": "Acme", "title": "New Grad SWE", "locations": ["Remote in USA"], "sponsorship": "Other"}
    kept = simplify.to_item(dict(base), "new_grad", now)
    assert kept is not None and location_label(kept.location, kept.work_mode) == "foreign"
    assert simplify.to_item(dict(base, sponsorship="U.S. Citizenship is Required"), "new_grad", now) is None
    assert simplify.to_item(dict(base, active=False), "new_grad", now) is None
    assert simplify.to_item(dict(base, category="Hardware"), "new_grad", now) is None
    intern = simplify.to_item(dict(base, title="SWE", terms=["Winter 2027"], locations=["Remote"]), "internship", now)
    assert intern.title == "SWE (Internship)" and intern.work_mode == "remote"


def test_remote_boards_region_and_rss():
    assert region_ok("Anywhere in the World") and region_ok("APAC") and region_ok(None)
    assert not region_ok("USA Only") and not region_ok("North America")
    rss = ("<rss><channel><item><title>Acme: Junior Python Developer</title><region>Anywhere in the World</region>"
           "<link>https://weworkremotely.com/remote-jobs/acme-junior</link><pubDate>Tue, 22 Sep 2026 10:00:00 +0000</pubDate>"
           "<description>&lt;p&gt;Build APIs&lt;/p&gt;</description></item>"
           "<item><title>Beta: Engineer</title><region>USA Only</region><link>https://w/2</link></item></channel></rss>")
    items = WeWorkRemotelySource(client=object()).parse(rss)
    assert len(items) == 1 and items[0].company == "Acme" and items[0].posted_date == "2026-09-22"


# ── Claude adapter (current Messages API shape) ──────────────────────────────────────────
class _FakeHTTP:
    def __init__(self, reply):
        self.reply, self.sent = reply, None

    def post_json(self, url, *, json=None, headers=None):
        self.sent = (url, json, headers)
        return self.reply

    def close(self):
        pass


def test_anthropic_adapter_reads_text_after_thinking_and_sends_current_shape():
    http = _FakeHTTP({"stop_reason": "end_turn", "content": [
        {"type": "thinking", "thinking": ""}, {"type": "text", "text": '{"eligible": true}'}]})
    p = AnthropicProvider(model="", api_key="k", client=http)
    assert p.complete_json("sys", "user") == {"eligible": True}
    _, body, headers = http.sent
    assert body["model"] == "claude-opus-5" and "temperature" not in body
    assert body["fallbacks"] == "default" and headers["anthropic-beta"] == "server-side-fallback-2026-07-01"


def test_anthropic_adapter_raises_on_refusal():
    http = _FakeHTTP({"stop_reason": "refusal", "stop_details": {"category": "cyber"}, "content": []})
    with pytest.raises(LLMError):
        AnthropicProvider(model="", api_key="k", client=http).complete_json("s", "u")
