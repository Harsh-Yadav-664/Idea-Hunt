# Build Plan — Market-Driven Build Opportunity Radar

This replaces the previous build phases.

The existing PRD can remain as a general reference for architecture and requirements, but **do not follow the old phase order or old source priorities**. The project has been re-scoped into a **Market-Driven Build Opportunity Radar**.

The objective is not to collect the largest number of listings.

The objective is to progressively build a system that can answer:

> **"What are people and companies currently trying to get built, buying, selling, funding, or solving — and which of those things would be worth me building for learning, portfolio development, or potential monetization?"**

Every phase must move toward that objective.

---

# Non-negotiable operating constraints

These override any phase detail below. If a phase would violate one of these, the constraint wins.

1. **~10–20 real opportunities per scan — not 100+.** A single scan should surface roughly 10 to 20 genuinely worthwhile opportunities. More than that in one scan is explicitly *not* wanted. Volume is not the goal; quality is. Enforced in code by `MIN_RELEVANCE` (relevance gate), `MAX_ITEMS_PER_SOURCE`, and `SCAN_ITEM_CAP` (default 20) in `.env` / `app/config.py`, applied by the buffer→rank→cap stage in `app/pipeline.py`.
2. **No dead links.** Every stored opportunity must point at a live, reachable listing. No 404s, no "no server to fulfil your request". Prefer source listings that stay live (e.g. Reddit's `new` feed over cached/expired endpoints). A link that can't be opened is a defect, not a low-priority nit.
3. **Quality over volume, always.** Given a choice between more rows and better rows, choose better rows. It is correct for a scan to return few items if few are genuinely worth building.
4. **This is a build-opportunity radar, not a job-finder.** The stored item must describe *something to build* (an automation, AI system, agent, n8n workflow, script, tool, SaaS/product, RAG or cybersecurity solution) — not an employment opening. A salary, job title, or "we're hiring a Senior X" post is **not** an opportunity. A company/job posting is admissible *only* as a secondary demand signal when it contains a concrete technical project that can be extracted; in that case store the **build requirement** ("Build an agentic document-processing pipeline") and discard the employment framing (role, seniority, salary). Reliable extraction of a build requirement from prose is an LLM task (Phase 8), so until that layer exists, veins that are predominantly employment posts (e.g. HN "Who is hiring?") stay **off by default**. Relatedly: **salaries, hourly wages, and annual/job compensation are never a project reward** — only an actual build/project/bounty/product price counts as a reward. The test for every record is: *"Does this tell me something practical someone wants built, bought, sold, funded, competed for, or solved?"* If it only says someone is hiring a person, filter it out.

---

# Phase 0 — Environment, accounts & project baseline

## Goal

Prepare the environment without prematurely committing the architecture to any particular source.

## You do

Set up:

- Project directory
- `.env`
- GitHub token
- One free LLM provider initially:
  - Groq OR Gemini
  - NVIDIA NIM can be added as another provider
- Any credentials required by the first validated source
- SQLite/database environment
- Existing application dependencies

Do not collect credentials for every possible website yet.

## Agent builds

Create the basic project structure with:

- configuration management
- environment-variable loading
- logging
- database initialization
- source-adapter abstraction
- LLM-provider abstraction
- basic CLI/application entry point

The architecture must make it possible to add:

`Source → Normalize → Deduplicate → Analyze → Score → Store → Display`

without rewriting the application.

## Done when

The application starts successfully with an empty database and no API key is hardcoded anywhere.

---

# Phase 1 — Core opportunity data model + source adapter architecture

## Goal

Build the foundation around an **opportunity**, not around a GitHub issue.

The central database entity should represent the underlying market opportunity.

It must be capable of representing:

- someone requesting a build
- a product/service being sold
- a company requirement
- a competition/problem statement
- an open-source opportunity
- a bounty
- a community demand signal
- other future market signals

## Agent builds

Design the core schema for concepts such as:

### Opportunity

Include fields for:

- title
- description
- canonical URL
- source
- source item ID
- discovered date
- published date
- signal types
- domain
- technologies
- problem statement
- requested solution
- price/reward
- currency
- normalized USD/INR values
- original source text
- status
- freshness
- confidence

### Market signals

Support multiple signals per opportunity.

For example:

`build_request + paid + automation`

or:

`open_source + paid_bounty + cybersecurity`

or:

`competition + ML + industry_problem`

Do NOT make these mutually exclusive categories.

### Source records

Maintain source provenance so that the same underlying opportunity can be associated with multiple sources.

### Analysis

Leave room for:

- demand score
- monetization score
- buildability
- estimated time
- learning value
- portfolio value
- reuse potential
- competition/saturation
- opportunity score

Do not necessarily implement every score yet.

## Important

Do not build source-specific assumptions into the database.

GitHub should be one adapter.

Reddit should be another.

Upwork another.

Kaggle another.

The core application should not care where an opportunity came from.

## Done when

You can insert a manually created example opportunity from:

1. a paid automation request
2. a company AI requirement
3. an open-source bounty

and all three can coexist in the same schema.

---

# Phase 2 — Source discovery & validation gate

## Goal

Before spending development time on scrapers, establish which sources actually provide useful market signals.

This phase exists specifically to prevent another situation where hundreds of technically valid records produce almost zero useful opportunities.

## For every proposed source

Determine:

1. What does it actually contain?
2. What kind of market signals does it provide?
3. Can it produce practical AI/ML/cyber/automation/software opportunities?
4. Does it expose prices/rewards?
5. How recent is the data?
6. Is there an API/RSS/public page?
7. Can it legally/reliably be accessed?
8. What are its rate limits?
9. How noisy is it?
10. Is it worth integrating?

Show 2–3 realistic example opportunities before implementing a questionable source.

## Initial source candidates

Investigate broadly:

### Buy/build demand

- Reddit
- Upwork
- Fiverr
- Freelancer
- PeoplePerHour
- relevant communities/forums

### Products/services already being sold

- Fiverr gigs
- Gumroad
- n8n ecosystem
- automation marketplaces
- AI tool marketplaces
- public product pages

### Competitions/problem signals

- Kaggle
- Zindi
- DrivenData
- Devpost
- AI/cybersecurity competitions

### Technical/open-source signals

- GitHub
- Algora
- Gitcoin
- major open-source ecosystems

### Company requirements

Relevant public company/job postings where the underlying technical requirement can be extracted.

Do not treat generic employment listings as valuable merely because they are jobs.

## Done when

There is a prioritized source roadmap based on:

**usefulness × accessibility × freshness × market signal quality**

rather than simply "which API is easiest to scrape."

---

# Phase 3 — First real market-demand source

## Goal

Implement the first source that produces genuine **build opportunities**, not merely technically valid records.

Choose the best validated source from Phase 2.

Prefer a source that can produce concrete examples such as:

> "Need an n8n workflow to automate X — $50."

> "Looking for someone to build a RAG chatbot — $100."

> "Need Python automation for business process X."

rather than generic jobs or random GitHub issues.

## Agent builds

Implement:

- source adapter
- pagination
- rate limiting
- retry/backoff
- normalization
- extraction of price/reward
- initial signal tagging
- storage
- source provenance

## You do

Run a small sample first.

Inspect the actual records manually.

Ask:

> "Would I genuinely consider building any of these?"

Do not scale the scraper until the answer is reasonably yes.

## Done when

The first source produces a useful sample of real-world build opportunities.

---

# Phase 4 — High-signal GitHub + paid bounty intelligence

## Goal

Add GitHub without returning to the old "scrape every issue" problem.

GitHub is valuable only when it produces meaningful technical signals.

## Include

### Paid

- Algora
- Gitcoin-linked bounties
- other verified bounty-backed opportunities

### High-signal open source

Prioritize:

- major organizations
- high-traction repositories
- widely used projects
- meaningful feature requests
- meaningful bugs
- security issues
- AI/ML/cyber/automation projects

Use meaningful traction as one signal, not as an absolute truth.

## Exclude

Do not flood the database with:

- typo fixes
- README changes
- beginner issues
- "good first issue"
- tutorial repositories
- tiny repositories
- cosmetic UI fixes
- trivial documentation work

## Critical test

The result:

> "Fix button alignment in a 20-star repository"

must not rank anywhere near:

> "Implement a major security feature in a widely used open-source project."

## Done when

GitHub contributes **high-value technical opportunities**, rather than hundreds of low-level issues.

---

# Phase 5 — Competition & industry-problem sources

## Goal

Add sources that reveal problems organizations are actively interested in solving even when there is no direct buyer attached.

Implement suitable sources such as:

- Kaggle
- Zindi
- DrivenData
- Devpost
- relevant AI competitions
- cybersecurity competitions
- company-sponsored challenges

## Extract

- problem
- domain
- organization
- prize/reward
- technologies
- deadline
- difficulty
- dataset availability
- real-world use case
- source URL

## Important

A competition is not valuable simply because it exists.

The system should identify:

> **What real problem is this competition exposing?**

For example:

> Fraud detection challenge

should become a market/technical signal around:

> Fraud detection systems are an active practical problem.

## Done when

Competition results appear alongside other opportunities in the same unified system.

---

# Phase 6 — Sell-side intelligence

## Goal

Discover what people are **already selling**, not just what people request.

This is critical because it provides a different form of market evidence.

Potential sources:

- Fiverr gigs
- Gumroad
- n8n workflow/template ecosystem
- automation marketplaces
- AI tool marketplaces
- public product pages
- relevant digital-product marketplaces

## Extract

For each useful listing:

- what is being sold
- price
- category
- technologies
- target customer
- what the buyer receives
- seller positioning
- recurring vs one-off
- evidence of popularity/sales if publicly visible

If actual sales counts are publicly visible, capture them.

For example:

> n8n workflow — $15 — 127 sales

is a much stronger market signal than:

> n8n workflow exists.

## Important

Do not implement a source simply because it is popular.

First validate whether useful public data is accessible without violating the site's rules.

## Done when

The tool can show:

> **"People are already selling this type of thing, and here is approximately what they charge."**

---

# Phase 7 — Multi-source normalization + deduplication

## Goal

Recognize when multiple websites are describing the same underlying opportunity.

For example:

- Reddit: "Need AI lead qualification"
- Fiverr: "AI lead qualification automation"
- Upwork: "Build lead scoring agent"
- n8n: lead qualification workflow

These may represent one broader market need.

## Agent builds

Implement:

- canonical URL matching
- source-ID matching
- normalized title matching
- semantic similarity where appropriate
- fuzzy matching
- duplicate confidence
- source aggregation

Do not blindly merge uncertain records.

Maintain provenance.

## Important new concept

Support **demand aggregation**.

If the same underlying problem appears repeatedly, increase its demand evidence.

Example:

> 1 request = weak signal

> 8 similar requests across 4 sources = strong signal

## Done when

The system can show both:

**Individual source evidence**

and:

**Aggregated market demand.**

---

# Phase 8 — AI opportunity analysis

## Goal

Now introduce the LLM as an analyst rather than merely a classifier.

The LLM should transform raw market records into structured opportunity intelligence.

## Analyze

For each sufficiently promising opportunity:

- underlying problem
- proposed solution
- target customer
- domain
- technologies
- implementation approach
- estimated difficulty
- estimated build time
- learning value
- portfolio value
- reusability
- monetization potential
- likely productization potential
- confidence

## Suggested implementation

Use structured JSON output.

Provider abstraction:

```text
LLMProvider
 ├── Groq
 ├── Gemini
 ├── NVIDIA NIM
 ├── OpenAI
 └── Anthropic
```

Provider should be selected through configuration.

## Token-efficiency rule

Do NOT send every raw listing to an expensive model.

Use:

**heuristics → dedup → basic filtering → LLM analysis**

Only analyze records that have enough signal to justify the cost.

## Done when

The system can take a raw listing and turn it into a useful build-oriented opportunity analysis.

---

# Phase 9 — Buildability + ROI scoring

## Goal

Turn market intelligence into a decision tool.

Add scores for:

- Demand
- Monetization
- Buildability
- Estimated effort
- Learning value
- Portfolio value
- Reusability
- Technical complexity
- Competition
- Recency
- Evidence strength

Then calculate an overall:

**Opportunity Score**

## Most important derived concept

### Value per unit effort

The system should help identify:

> **"What gives me the most learning + portfolio + potential earning value for the least time/resources?"**

For example:

**6-hour n8n automation**

may rank above:

**40-hour custom SaaS**

even if the SaaS has a theoretically higher selling price.

This is because the tool is helping me decide what to build **next**, not what has the largest theoretical market.

## Done when

I can filter for things such as:

- under 5 hours
- under 10 hours
- high learning
- high monetization
- high portfolio value
- high demand
- high reuse

and get meaningful rankings.

---

# Phase 10 — Build recommendation engine

## Goal

Move from:

> "Here are listings."

to:

> **"Here are the things you should consider building."**

Add recommendations such as:

### Best to build this week

### Best quick project

### Best learning project

### Best portfolio project

### Best monetization opportunity

### Best reusable product

### Best cybersecurity opportunity

### Best AI/agent opportunity

### Best n8n opportunity

### Best project under 10 hours

## Example

> **Build: AI Lead Qualification Workflow**

Why:

- 9 related market signals
- $40–$250 observed prices
- can be built in 6–8 hours
- high reuse
- high portfolio value
- teaches n8n + LLM + APIs
- can become a reusable template/service

This is the core experience the project should eventually provide.

---

# Phase 11 — UI / Market Radar dashboard

## Goal

Transform the existing Project Finder UI into a **Market Radar**.

The UI should prioritize useful opportunities rather than raw source records.

Potential views:

### All Opportunities

Everything useful.

### Build Requests

People explicitly asking for something to be built.

### Paid

Items with monetary signals.

### Being Sold

Existing products/services/workflows.

### Company Requirements

Technical requirements extracted from company postings.

### Competitions

Challenges and real-world problems.

### Open Source

Meaningful contributor opportunities.

### Bounties

Paid technical opportunities.

And domain filters:

- AI
- ML
- Cybersecurity
- Automation
- n8n
- Agents
- RAG
- Scripts
- Tools
- DevOps
- Security

## Filters

- price
- reward
- minimum opportunity score
- build time
- difficulty
- demand
- monetization
- learning
- portfolio
- recency
- source
- domain
- technology

## Done when

Opening the application feels like browsing:

> **"What should I build?"**

rather than:

> **"What GitHub issues were scraped?"**

---

# Phase 12 — Opportunity detail page

## Goal

Make every promising opportunity actionable.

A detail page should show:

### Market signal

Where this came from and why it matters.

### Original request

The actual source content/link.

### Market evidence

How many similar signals exist.

### Price evidence

Observed prices/rewards.

### What to build

Normalized problem statement.

### Suggested implementation

Recommended stack/tools.

### Estimated effort

Approximate time and difficulty.

### Potential

- Learning
- Portfolio
- Reuse
- Monetization

### Suggested next action

For example:

> Build a generic n8n version first.

> Create a reusable Python CLI.

> Build an MVP RAG system.

> Combine this with an existing security tool.

This turns the scraper into an actual project-planning tool.

---

# Phase 13 — Saved projects + personal workflow

## Goal

Connect market discovery to actual building.

Add personal states such as:

- New
- Interested
- Investigating
- Planned
- Building
- Built
- Published
- Listed for sale
- Sold
- Ignored

This information must be completely separate from scraped source state.

The scraper must never overwrite personal progress.

## Future possibility

A completed project can retain:

- original market signals
- what was built
- GitHub URL
- portfolio URL
- technologies learned
- time spent
- eventual revenue

This eventually creates a feedback loop between:

**market → build → portfolio → monetization**

## Done when

I can select an opportunity and turn it into a personal project without losing its original market evidence.

---

# Phase 14 — Source expansion

Only after the core pipeline works should additional sources be added systematically.

Potential later sources:

- additional freelance marketplaces
- additional communities
- LinkedIn/public company signals
- RSS feeds
- niche AI communities
- cybersecurity communities
- additional marketplaces
- additional competition platforms
- other public web sources

Each new source must use the same adapter architecture.

For every source, evaluate:

**Data quality × relevance × accessibility × freshness × maintenance cost**

Do not add a source merely to increase the number of sources.

---

# Phase 15 — Search / query / recommendation intelligence

Later, allow natural queries such as:

> "Show me AI automation projects under 10 hours."

> "What n8n workflows are people currently paying for?"

> "Show me cybersecurity opportunities above $100."

> "What can I build this weekend that will teach me agentic AI?"

> "Find things that are being sold repeatedly and could be productized."

> "Find practical projects similar to what I have already built."

> "Find high-demand projects that I could build using n8n instead of custom code."

The system should answer from its **collected market evidence**, not hallucinate project ideas.

---

# Phase 16 — Portfolio intelligence

Long-term extension.

Once I have completed projects, the system should be able to identify gaps:

> "You have several security projects but very little evidence of production AI automation."

> "You have n8n workflows but no reusable commercial templates."

> "This market opportunity overlaps strongly with your existing project X — you could extend it rather than start from zero."

This would turn the project into a longer-term:

**market intelligence + learning planner + portfolio planner + monetization assistant.**

This is future scope, not required for the first MVP.

---

# MVP milestone

The first meaningful MVP is NOT:

> "GitHub + Algora + Kaggle scraped successfully."

The first meaningful MVP is:

> **Open the tool and find 20–50 recent, genuinely interesting, practical things I could realistically build, with enough market evidence to understand why they are worth considering.**

Those results should include a useful mixture of:

- paid requests
- unpaid but strong market demands
- things already being sold
- company requirements
- competitions/problem statements
- meaningful open source
- bounties

and should clearly show:

**what the problem is + what could be built + why it matters + price if available + estimated effort + potential value.**

If the tool collects 10,000 records but I still cannot find something I want to build, the MVP has failed.

---

# Development rule

Do not build multiple major phases simultaneously.

For each phase:

1. Implement
2. Run on a small sample
3. Inspect the actual output
4. Verify it against the product goal
5. Fix problems
6. Only then move to the next phase

The critical validation question throughout the project is:

> **"Would I genuinely consider building something based on this result?"**

If the answer is consistently no, stop adding more sources and fix the quality/scoring/problem extraction instead.

The goal is **useful market intelligence, not maximum scraping volume.**