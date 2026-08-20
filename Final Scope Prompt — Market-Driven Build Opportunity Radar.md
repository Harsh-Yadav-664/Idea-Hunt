# FINAL SCOPE CORRECTION — READ THIS BEFORE CHANGING CODE

Stop and re-scope the project before making further implementation changes.

The current implementation is fundamentally too narrow. It has successfully demonstrated scraping, but it is optimizing for the wrong thing: collecting GitHub issues rather than discovering **real-world opportunities for things I could build**.

## 1. The actual product

This project is a:

> **Market-Driven Build Opportunity Radar**

It should continuously discover things that people, businesses, developers, organizations, communities, or competitions are:

- asking to be built
- paying someone to build
- buying
- selling
- funding
- competing to solve
- publicly trying to solve
- repeatedly requesting
- using in real-world workflows
- describing as a business/technical requirement

and turn those signals into:

> **"Here are practical things I could build next."**

The tool is NOT fundamentally a:

- GitHub issue finder
- bounty finder
- freelance-job finder
- job board
- competition aggregator
- open-source contribution finder

Those are only **sources of market signals**.

The core question the tool must answer is:

> **What real, practical AI/ML/cybersecurity/automation/software problems are people currently trying to solve, and which of those would be worth me building?**

---

# 2. Why I want this

I don't want to waste hours asking an LLM:

> "What should I build with n8n?"

and receive generic portfolio projects such as:

- Gmail spam filter
- weather app
- basic chatbot
- todo application
- generic RAG demo
- random CRUD application

Instead, I want the internet to tell me what is actually useful.

For example, if people are currently asking for:

> "Build an n8n workflow that takes Shopify orders, updates inventory, sends WhatsApp notifications and generates a daily report."

then I can learn n8n by building something that is **already connected to a real market requirement**.

That gives me:

1. Better learning
2. Faster practical skill development
3. Better portfolio projects
4. Better understanding of current industry demand
5. A possible product/service to sell
6. Less time wasted on project ideation
7. Evidence that the project is actually useful

The goal is essentially:

**Market demand → project idea → build → portfolio/product → potential monetization**

---

# 3. Money is NOT a requirement — it is a preferred signal

This distinction is extremely important.

Do NOT filter the system to only paid opportunities.

A project can be extremely valuable even if there is no explicit price.

For example:

- a company publicly describing a difficult AI workflow
- an important cybersecurity problem
- a Kaggle/DrivenData challenge
- a major open-source project with a meaningful technical problem
- a repeated community request
- an emerging technology companies are actively experimenting with

These can all be excellent things to build.

However, **when money/reward/price information exists, I want it captured and surfaced because it tells me how commercially valuable the problem may be.**

For example:

- "Build this for $30"
- "$500 bounty"
- "₹2,000 for this automation"
- "$100/month workflow"
- "n8n template sold for $15"
- "Similar service listed for $200"
- "Competition prize $10,000"

Money therefore acts as a **market-strength / monetization signal**, not a hard eligibility requirement.

The UI should allow:

- No price filter
- Any paid opportunity
- ₹500+
- ₹1,000+
- ₹5,000+
- $10+
- $50+
- $100+
- $500+
- Custom

But a high-quality free opportunity should still remain discoverable.

---

# 4. What kinds of things I want to discover

My main areas are:

### AI / ML

- LLM applications
- RAG
- AI agents
- agentic systems
- multi-agent workflows
- AI automation
- document intelligence
- AI assistants
- AI-powered business tools
- computer vision
- ML pipelines
- data/AI infrastructure

### Automation

- n8n
- Make/Zapier-style workflows
- API integrations
- business process automation
- CRM automation
- lead automation
- reporting automation
- document automation
- browser automation
- Python automation
- scheduled/background automation

### Cybersecurity

- VAPT automation
- security assessment
- vulnerability management
- TPRM
- security workflows
- AI security
- SOC automation
- DevSecOps
- security reporting
- threat intelligence
- security tooling
- automated reconnaissance/assessment
- compliance/security automation

### Software/tools

- useful CLI tools
- developer tools
- SaaS ideas
- scripts
- APIs
- integrations
- data pipelines
- productivity tools
- internal business tools
- niche software

The system should prioritize these areas but remain capable of discovering valuable adjacent opportunities.

---

# 5. Sources should be broad

Do not artificially restrict the project to three sources.

Potential sources include:

### Direct demand

- Upwork
- Fiverr
- Freelancer
- PeoplePerHour
- Reddit r/forhire
- Reddit r/slavelabour
- Reddit r/n8n
- Reddit r/automation
- relevant AI/ML communities
- cybersecurity communities
- public forums
- public project requests

### Things already being sold

- Fiverr gigs
- Gumroad
- n8n workflow/template ecosystem
- automation marketplaces
- AI tool marketplaces
- GitHub projects with commercial offerings
- other public marketplaces

### Competitions/problem statements

- Kaggle
- Zindi
- DrivenData
- Devpost
- AI competitions
- cybersecurity competitions
- company-sponsored challenges

### Open source / technical demand

- GitHub
- Algora
- Gitcoin
- major open-source projects
- meaningful issues from large/high-traction organizations

### Company requirements

Company/job postings can also be useful **when they contain an actual technical requirement that could be turned into a buildable project**.

For example:

> "Looking for someone to build an AI agent that qualifies leads."

The valuable information is NOT:

> "Apply for this job."

The valuable information is:

> "Companies are willing to pay for AI lead-qualification systems."

Therefore, don't blindly exclude job postings.

However, discard generic employment listings such as:

> "Senior Python Developer — 3 years experience."

The system should extract **project/problem demand**, not employment opportunities.

---

# 6. Source ≠ category

Do not make categories equivalent to sources.

One source can contain multiple types of useful signals.

For example:

### GitHub + Algora

Could be:

`open_source + paid_bounty + cybersecurity`

### Fiverr

Could be:

`service_for_sale + n8n + automation + paid`

### Reddit

Could be:

`buy_request + AI + RAG + paid`

### Kaggle

Could be:

`competition + ML + industry_problem`

### Company posting

Could be:

`company_requirement + AI + automation`

The database/schema should support multiple tags/signals.

---

# 7. The key transformation: raw listing → build opportunity

Do not simply scrape and display the original text.

For each useful item, extract/derive:

- Original title
- Original description
- Source
- URL
- Date discovered
- Original publication date if available
- Signal type
- Domain
- Technologies
- Problem being solved
- What is actually being requested
- Target user/business
- Price/reward if available
- Currency
- Recurring vs one-off demand if identifiable
- Evidence of demand
- Similar opportunities found
- Competition/saturation estimate
- Estimated implementation difficulty
- Estimated build time
- Suggested technologies
- Suggested implementation approach
- Potential reusability
- Potential portfolio value
- Potential learning value
- Potential monetization value
- Confidence

Most importantly, derive:

> **What could I actually build from this?**

---

# 8. Add an AI opportunity-analysis layer

The LLM should NOT merely classify whether something is "good."

It should analyze the opportunity.

For each candidate, eventually produce something like:

### Opportunity

**AI Lead Qualification Agent**

### Market signal

7 similar requests/listings found across sources.

### Observed price

$50–$250

### What people want

Automatically qualify inbound leads, enrich them, score them and push qualified leads into a CRM.

### Possible implementation

n8n + CRM API + LLM + enrichment API

### Estimated build time

6–10 hours

### Difficulty

Medium

### Reusability

High

### Learning value

High

### Portfolio value

High

### Monetization potential

High

### Recommendation

**Build candidate**

This is much more useful than displaying the raw listing.

---

# 9. Buildability / ROI analysis

The tool should eventually help answer:

> **What can I build quickly that gives me the highest combined learning, portfolio and earning potential?**

Score opportunities on dimensions such as:

- Market Demand
- Monetization Potential
- Buildability
- Estimated Time
- Learning Value
- Portfolio Value
- Reusability
- Technical Complexity
- Competition/Saturation
- Recency
- Evidence Strength

Then calculate an overall opportunity score.

For example:

| Opportunity | Time | Demand | Learning | Reuse | Money Signal | Priority |
|---|---:|---:|---:|---:|---:|---:|
| n8n lead automation | 4h | High | High | High | $30–150 | Very High |
| RAG document assistant | 8h | High | High | High | $50–250 | Very High |
| VAPT automation | 20h | Medium | Very High | Very High | $200+ | High |
| Tiny GitHub typo fix | 10m | None | Very Low | None | $0 | Ignore |

The exact numbers can initially be approximate.

The purpose is to help me find:

> **high-value opportunities relative to time/resources required.**

---

# 10. Add technology/build suggestions

The tool should eventually answer:

> "How could I build this efficiently?"

For each opportunity, suggest possible implementation paths such as:

- n8n
- Python
- TypeScript
- FastAPI
- LLM API
- RAG
- vector database
- browser automation
- Docker
- GitHub Actions
- existing open-source tools
- APIs
- Claude/Gemini/Groq
- agentic architecture
- MCP
- other relevant technologies

It should also identify when something can be substantially accelerated with existing tools.

For example:

> "This looks like a 20-hour custom Python project, but 70% can probably be implemented using n8n + existing APIs."

That is exactly the kind of insight I want.

---

# 11. The long-term portfolio loop

The project should eventually help me continuously build a portfolio based on real demand.

For example:

## Agentic Workflows

- AI security assessment workflow
- RAG research agent
- autonomous vulnerability-analysis workflow
- business process agent

## n8n Workflows

- lead qualification
- CRM automation
- document processing
- security workflows
- reporting automation

## Scripts

- Python business automation
- security automation
- data processing
- API integrations

## Tools

- AutoPentest / Blackwing
- TPRM AI automation
- security assessment tools
- AI-powered security tools
- other practical products discovered from the market

The important difference is:

**I don't want to invent these projects first and then try to convince myself they are useful.**

I want:

**Real-world signal → project → implementation → portfolio → potentially sellable product/service.**

---

# 12. Deduplication and demand aggregation are important

The same underlying problem may appear:

- on Reddit
- on Fiverr
- on Upwork
- in a competition
- in a company requirement
- in an n8n marketplace
- in GitHub

Do not treat these as completely unrelated opportunities.

Eventually the system should be able to recognize:

> "These 8 listings are actually variations of the same underlying market need."

That is a powerful signal.

For example:

**"AI document processing automation"**

appears 9 times across 4 sources.

That should increase the demand score.

A single random request is one signal.

Ten independent requests are a much stronger signal.

---

# 13. Money should influence ranking, not destroy discovery

If an opportunity has a price:

Capture it.

If it has no price:

Still consider it.

If multiple similar opportunities have prices:

Aggregate them.

For example:

> 8 similar requests  
> Observed prices: $30, $50, $75, $120, $200  
> Median: $75  
> Highest: $200

That gives me much better information than simply:

> "People want an automation."

It tells me:

> "There appears to be a real market and this is roughly what people are paying."

---

# 14. Open source must be filtered aggressively

Keep meaningful open-source signals.

Prioritize:

- major organizations
- high-star repositories
- widely used projects
- meaningful feature requests
- meaningful bugs
- security vulnerabilities
- architecture problems
- AI/ML/cybersecurity/automation projects
- paid bounties
- issues that would genuinely be valuable to contribute to

Discard:

- typo fixes
- README edits
- beginner issues
- "good first issue"
- tutorial repositories
- tiny projects
- trivial UI changes
- cosmetic changes
- low-value documentation tasks

I am not trying to farm GitHub contribution numbers.

I want either:

**meaningful learning / meaningful contributor credibility / meaningful technology signal.**

---

# 15. AI provider architecture

The AI analysis layer must be provider-agnostic.

Initially I want free/cheap providers:

1. Groq
2. Gemini
3. NVIDIA NIM

Later:

- OpenAI
- Anthropic
- other providers

Use one common interface and configuration-driven provider selection.

Do NOT couple the application to one provider.

Also minimize LLM usage:

**Cheap deterministic filtering → deduplication → LLM analysis only for candidates that actually need semantic analysis.**

Do not spend $100 worth of tokens analyzing garbage.

---

# 16. UI goal

The UI should eventually feel like a **market radar**, not a GitHub issue browser.

Useful filters/tabs could include:

- All
- Build Requests
- Paid Opportunities
- Products Being Sold
- Company Requirements
- Competitions
- Open Source
- Bounties
- AI
- Automation
- n8n
- Cybersecurity
- ML
- Agents
- Scripts
- Tools

And filters such as:

- Minimum price
- Maximum build time
- Difficulty
- Domain
- Technology
- Opportunity score
- Demand
- Monetization potential
- Recency
- Source

A user should be able to ask:

> "Show me AI automation projects under 10 hours that have evidence of people paying for them."

and get useful results.

---

# 17. Example of the desired final result

A good result should look conceptually like:

---

**AI Lead Qualification + CRM Automation**

**Signal:** 11 related public requests/listings  
**Sources:** Reddit + Fiverr + Upwork  
**Observed price:** $40–$250  
**Domain:** AI / Automation / CRM  
**Stack:** n8n + LLM + CRM API  
**Estimated build:** 4–8 hours  
**Difficulty:** Medium  
**Demand:** High  
**Learning:** High  
**Portfolio:** High  
**Reuse:** Very High  
**Monetization:** High

**Why it matters:**  
Multiple independent buyers are requesting similar automation.

**What you could build:**  
A reusable n8n workflow that qualifies inbound leads, enriches them, scores them and pushes qualified leads into a CRM.

**Potential next step:**  
Build a generic version → publish demo → turn into template/service → customize for individual clients.

---

That is the level of usefulness I want.

---

# 18. Success criteria

Do NOT measure success by:

> "We scraped 10,000 records."

Measure success by:

> **"I opened the tool and found 5–20 projects I genuinely want to build."**

A successful scrape should produce things that make me think:

- "I could actually build this."
- "I could learn something useful from this."
- "Companies actually need this."
- "Someone is paying for this."
- "I could turn this into a portfolio project."
- "I could potentially sell this."
- "This is much better than inventing another generic project."

If the database contains thousands of technically valid listings but none of them are useful to build, the system has failed.

---

# 19. Do not over-constrain the implementation

Do NOT hard-code the system around only:

- Reddit
- Algora
- GitHub
- Kaggle

Those are examples of sources.

Design source adapters so new sources can be added without redesigning the system.

Similarly, do not hard-code the system around:

- paid
- unpaid
- open source
- freelance

Those are signals/categories, not the product definition.

The architecture should allow additional sources and signal types later.

---

# 20. Before implementing uncertain sources

For a new source where access method, legality, API availability, scraping feasibility or data quality is uncertain:

First investigate it and report:

1. What the source contains
2. What useful opportunities it could provide
3. 3 realistic example results
4. Which market signal each represents
5. Whether price/reward information is available
6. How it can technically be accessed
7. Whether the approach is reliable/free
8. Whether it is worth integrating

Do not spend large amounts of API/LLM tokens implementing a source before validating that it actually contributes useful market signals.

For sources with an obvious, reliable public API and clearly relevant data, implementation can proceed normally.

---

# 21. Final definition

The one-sentence definition of the project is:

> **A continuously updated market intelligence and build-opportunity radar that discovers real-world AI, ML, cybersecurity, automation, n8n, agentic, scripting and software problems from across the internet, analyzes their demand, price, difficulty and potential value, and helps me decide what is worth building next for learning, portfolio development and potential monetization.**

The money component is **optional but strongly useful**.

A free problem can be worth building.

A $30 problem can be worth building.

A $500 problem can be extremely interesting.

A repeated $20 workflow can be more valuable than a single $1,000 custom project if it can be productized and sold repeatedly.

The tool should help me see those distinctions.

**Do not proceed from the current GitHub-focused scope. Re-evaluate the existing PRD and architecture against this definition first, identify what must change, and then implement accordingly.**