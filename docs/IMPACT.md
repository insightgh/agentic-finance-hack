# Why Rewind matters: verified numbers

Every industry figure below was checked against its source page by an independent fact-checking pass on 2026-12-05.
Surveys marked *vendor* were run or paid for by companies that sell finance software, so name the source when you
quote them.

## 1. Payment matching is still manual and error-prone

| Number | What it says | Source |
|--------|--------------|--------|
| **70%** | Median auto-match rate even *with* cash-application software, so roughly 30% of payments are still matched by hand | The Hackett Group, Cash Application Digital World Class Matrix, Aug 2025 |
| **30%** | Only 30% of organizations fully automate reconciling payments to invoices | Tungsten Automation, 1,150 finance leaders, 2026 (*vendor*) |
| **51%** | Finance leaders who say applying and reconciling payments is a significant challenge | Versapay and Wakefield Research, 400 NA finance leaders, 2026 (*vendor*) |
| **20–50 hrs/month** | Time per team spent on cash reconciliation | Ledge, 2025 benchmark (*vendor*) |
| **$600B** | Excess working capital tied up in receivables at the top 1,000 US companies (18-day DSO gap between top and median performers) | The Hackett Group, 2025 US Working Capital Survey |

## 2. Errors are common and costly

| Number | What it says | Source |
|--------|--------------|--------|
| **18% / 59%** | Accounting staff who make financial errors at least daily / several times a month | Gartner controllership survey, n=497, 2024 |
| **68%** | Finance leaders who say manual work leaves them vulnerable to errors | BlackLine survey, via Journal of Accountancy, 2024 |
| **60%** | Organizations estimating that 2% or more of revenue is at risk from billing errors | DigitalRoute, n=631, 2026 (*vendor*) |
| **29% vs 17%** | First detect billing issues through customer disputes vs through automated controls | DigitalRoute, n=631, 2026 (*vendor*) |
| **27%** | AR teams spending at least half their time resolving invoice disputes | Versapay and Wakefield Research, via PYMNTS (*vendor*) |
| **26%** | Businesses that stopped working with a buyer or supplier over payment delays | American Express Trendex, n=1,000, 2025 |
| **300,000+ / 17%** | US accountants and auditors who left their jobs in two years / drop in the profession's workforce | WSJ via Fortune, 2023 |

## 3. AI agents are arriving, but trust is the bottleneck

| Number | What it says | Source |
|--------|--------------|--------|
| **59%** | Finance functions using AI, with 34% of adopters using it for error or anomaly detection | Gartner AI in Finance Survey, n=183, 2025 |
| **30% → 75%** | Active AI use in finance since 2024; only **42%** can fully assure their AI outputs | KPMG Global AI in Finance, May 2026 |
| **54%** | CFOs at $1B+ North American companies who name integrating AI agents as a finance transformation priority | Deloitte CFO Signals, n=200, Q4 2025 |
| **#1 barrier** | Trust is the top barrier to agentic AI in finance (21.3%); 19.9% don't trust agents at all | Deloitte webcast poll, 3,300+ attendees, 2025 |
| **86% / 14%** | Mid-market CFOs whose teams have hit inaccurate or "hallucinated" AI data / who completely trust AI for accounting data | Wakefield Research for Maximor, n=100, 2025–26 (*vendor*) |
| **26%** | Share of finance teams' work time spent verifying or correcting AI outputs | Datarails, via CFO Dive, 2026 (*vendor*) |
| **>40%** | Agentic AI projects Gartner expects to be cancelled by end of 2027, citing cost, unclear value or inadequate risk controls | Gartner, June 2025 |

## 4. What Rewind measured

Synthetic benchmark (36 scenarios) and live runs on Atlas, Archil, Cognee and Gemini. These measure Rewind's code on
synthetic data, not real-world accuracy.

| Number | What it says |
|--------|--------------|
| **92% vs 42%** | Decision accuracy, Rewind vs a standard agent (22/24 vs 10/24) |
| **84% less** | Money still misallocated at the end of the run ($91k vs $559k) |
| **88% fewer** | Allocations still contradicting the verified remittance (2 vs 17) |
| **0** | Accounting invariant violations across all checkpoints |
| **$60k vs $180k** | Real impact vs naive impact count (a 3× overstatement avoided) |
| **2/2 vs 0/2** | Learning test after vs before the lesson |
| **~65 s** | One live recovery: detect, trace, test 3 fixes in sandboxes, fix atomically, learn |

## One-line pitch

> Finance teams are adopting AI fast, but trust is the #1 barrier. 86% of CFOs in one poll say their team has
> already hit bad AI data, and Gartner expects over 40% of agentic AI projects to be cancelled. Rewind is the safety
> net: it catches an agent's financial mistakes, tests fixes in isolated sandboxes, applies only the safe one, and
> makes sure the agent doesn't repeat it.
