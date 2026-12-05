<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-white.png">
    <img src="docs/assets/logo.png" alt="Rewind" width="320">
  </picture>
</p>

# Rewind

**The financial agent that learns how to fix itself.**

- **Live demo:** https://rewind-ebqe.onrender.com (free tier: the first visit after idle can take up to a minute)
- **Demo video (2:36, narrated):** [brag-output/demo/rewind-demo.mp4](brag-output/demo/rewind-demo.mp4)
- **Presentation:** [presentation/Rewind_Cinematic_Story.pdf](presentation/Rewind_Cinematic_Story.pdf)

Rewind is a hackathon prototype for autonomous finance operations. It watches for a moment when an agent's
*memory* led to a wrong financial decision. It then traces every downstream operation that decision touched,
designs competing recovery strategies, and tests each one in its own isolated sandbox fork. It validates the
results deterministically and commits the safest authorized correction atomically. Finally, it rewrites the
shared memory so the same mistake does not happen again, for this client and for the next agent that asks.

> Synthetic data only. No real money moves, no real collection messages are sent, and this is not production
> accounting software. See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for exactly what is live, what is
> local, and what is not done.

---

## The scenario

Tenant **acme** has a customer, **Meridian Technologies**, with two open $60,000 invoices:

| Invoice  | Amount  | Status                                   |
|----------|---------|------------------------------------------|
| INV-1042 | $60,000 | due in 30 days                           |
| INV-1047 | $60,000 | 10 days overdue                          |

1. Payment **PAY-9001** ($60,000) arrives with the memo *"December enterprise services"*. That memo could match
   either invoice.
2. The accounting agent recalls an old, **unverified** heuristic memory: *"Meridian enterprise payments
   generally correspond to INV-1042."* It applies the cash to INV-1042.
3. Downstream, the collections agent queues a reminder for INV-1047, which still looks overdue. The treasury
   agent books a forecast that expects another $60k from Meridian that will never arrive.
4. A **verified remittance** arrives from the trusted bank feed: PAY-9001 was for **INV-1047**. A MongoDB change
   stream picks it up and Rewind starts on its own.

Rewind then:

- **Detects** the contradiction deterministically: verified evidence disagrees with the current allocation.
- **Traces** the blast radius with `$graphLookup` over the dependency graph (allocation → invoice statuses →
  collection reminder → forecast). It reports **$60,000** actually misapplied, not the naive $180,000 sum
  of everything touched.
- **Plans** three strategies:
  - **A:** naive re-apply. It **fails** the over-allocation, unapplied-cash and dependent-collections
    invariants.
  - **B:** compensating correction. It reverses the allocation with a compensating journal entry, re-applies
    the payment, cancels the reminder and recalculates the forecast. It **passes**, costs about $11 in
    operations and moves no cash.
  - **C:** refund and re-collect. It moves external cash, so it **requires human approval** and costs more.
- **Simulates** every plan in its own **Archil** fork of a baseline disk. Each fork runs a stdlib-only
  deterministic simulator. The backend then **re-runs the same simulator itself** and rejects the plan unless the
  result hashes match. A sandbox is never the authority.
- **Authorizes** against tenant policy:
  - *acme* auto-executes reallocations up to $100,000.
  - *borealis* auto-executes only up to $10,000 and needs a **director's scoped, expiring approval** above
    that.
- **Executes** in one **MongoDB multi-document transaction**. Inside it, the commit is checked against an
  idempotency key, an optimistic state version and the base-snapshot hash, and then re-validated. History is
  never deleted: corrections are compensating entries.
- **Learns.** Through a transactional outbox it writes a verified **lesson** to **Cognee**. The lesson says:
  *for Meridian, prefer verified remittance; if ambiguous, hold as unapplied cash and ask.* It then supersedes
  the old heuristic in both the registry and Cognee.
- **Proves it learned.** In two *unseen* payments for the same customer, the legacy agent (frozen heuristic)
  gets both wrong. The Rewind-guarded agent recalls the lesson from Cognee in a fresh session. It applies the
  payment that has a verified remittance and **holds** the one without.

---

## Architecture

```
React dashboard (Vite, TS, Tailwind, React Flow, Recharts)
        │  REST + SSE (/api/events/stream)
FastAPI backend ───────────────────────────────────────────────────────────────────────┐
  incident_detector  ← MongoDB change stream on `evidence` inserts                      │
  recovery_orchestrator  (state machine: DETECTED → INVESTIGATING → IMPACT_TRACED →     │
     PLANNING → SIMULATING → VALIDATING → EXECUTING | AWAITING_APPROVAL →               │
     MEMORY_UPDATING → RECOVERED;  FAILED / STALE_STATE / INSUFFICIENT_EVIDENCE /        │
     REJECTED / MEMORY_SYNC_PENDING)                                                      │
  ├─ ReasoningProvider   Gemini (structured JSON)      │ LOCAL: deterministic-reasoner    │
  ├─ SandboxProvider     Archil disks + forks + exec    │ LOCAL: local-subprocess (APFS)   │
  ├─ MemoryProvider      Cognee (remember/recall/…)     │ LOCAL: local-memory (Mongo)      │
  ├─ MarketDataProvider  Nimble (SOFR + Fed holidays)   │ LOCAL: static, labelled defaults │
  ├─ policy_engine / approvals (scoped, expiring, single-use)                             │
  └─ ledger.commit_plan  → one MongoDB transaction (snapshot read concern, majority write)│
MongoDB (Atlas or self-hosted replica set): ledger, allocations, journal, dependencies,  │
  incidents, plans, approvals, memory registry, outbox, events, sandbox runs, benchmarks ┘
```

Every provider has an honest LOCAL fallback. `/api/health` and the dashboard header report each provider as
**LIVE**, **LOCAL**, **UNCONFIGURED** or **ERROR**, with the reason. Local runs are never labelled as Archil
executions, and memory improvement is never claimed when the provider call failed.

### Why the LLM is never the authority

Gemini investigates, proposes candidate plans, drafts the lesson and explains the choice, all as
schema-validated JSON. It never decides validity. Gemini Decision 1 can move a plan to human approval. It can
never approve a plan the deterministic policy would not. A plan can only touch the ledger through a whitelisted set of
typed operations:

- `REVERSE_ALLOCATION`
- `APPLY_PAYMENT`
- `CANCEL_PENDING_REMINDER`
- `RECALCULATE_FORECAST`
- `REQUEST_CLARIFICATION`
- `REQUEST_APPROVAL`
- `PROPOSE_REFUND`

The deterministic simulator executes those operations and checks 15 invariants, for example:

- the journal balances
- amounts are integer cents
- no payment is over-allocated
- unapplied cash is never negative
- the sub-ledger reconciles
- history is preserved
- dependent collections are corrected
- the forecast is consistent
- there is no unauthorized cash movement
- the plan hash matches

Generated code is never executed.

### Learning that can't escalate privileges

Learned memories are advisory. Only an **ACTIVE, verified LESSON** in the MongoDB memory registry can change
an allocation decision. Even then it can only make the agent *more* conservative: require verified evidence, or
hold and ask. Human feedback is stored as preference or fact-correction memory. It never changes approval
thresholds. Standing policy changes need an admin token, and the API returns `403` for model-initiated
attempts.

---

## Running it

Requirements: Python 3.11, Node 20+, macOS or Linux.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
```

```bash
cp .env.example .env   # then fill in whichever sponsor keys you have
```

**Database.** Use MongoDB Atlas by setting `MONGODB_URI` to the `mongodb+srv://…` string; transactions and
change streams work on every Atlas tier. Or run a local single-node replica set:

```bash
scripts/install_mongo.sh
```

```bash
scripts/start_mongo.sh
```

**Backend** (http://127.0.0.1:8000, OpenAPI at `/docs`). It seeds both synthetic tenants on first start.

```bash
scripts/run_backend.sh
```

**Dashboard** (http://localhost:5173):

```bash
npm --prefix frontend install && npm --prefix frontend run dev
```

### Live sponsor integrations

| Provider | Turns LIVE when                                                     | Used for |
|----------|---------------------------------------------------------------------|----------|
| MongoDB  | `MONGODB_URI` reaches Atlas or a replica set                        | Authoritative ledger, transactions, `$graphLookup`, change streams, idempotency, outbox |
| Archil   | `ARCHIL_API_KEY` (+ `ARCHIL_REGION`)                                | Baseline disk + one fork per candidate plan; the simulator runs inside each fork |
| Cognee   | `COGNEE_API_KEY` + `COGNEE_BASE_URL` (Cloud) or `GEMINI_API_KEY` (embedded SDK) | Shared tenant-scoped memory: recall before decisions, verified lessons, supersession, `improve` |
| Gemini   | `GEMINI_API_KEY`                                                     | `gemini-4-hydrogen` via the Interactions API: investigation, plan proposals, lesson drafting, selection rationale (JSON schema output, hard deadline + circuit breaker) |
| Gemini Decision 1 | `GEMINI_API_KEY`                                            | `gemini-decision-1` (v1beta) scores the selected plan. It is advisory and **escalation-only**. Its probabilities are shown as returned, with no calibration claim. |
| Nimble   | `NIMBLE_API_KEY`                                                     | Live market context pinned into snapshots: SOFR (cost of capital), Fed holiday calendar |

Sandboxes never receive MongoDB credentials, payment credentials or API keys. They get the simulator
source, a sanitized snapshot and a plan, and nothing else.

### Deploying

`Dockerfile` and `render.yaml` deploy Rewind as one web service (the API serves the built dashboard). See
[docs/DEPLOY.md](docs/DEPLOY.md) for the Render steps and the Atlas network-access setting.

### Tests and benchmark

```bash
cd backend && ../.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python scripts/run_benchmark.py
```

The benchmark runs a set of generated mis-allocation scenarios through the recovery pipeline. It reports
detection, plan validity, correct-plan selection and learning transfer honestly, including failures. Results
are in [benchmark/results.md](benchmark/results.md).

---

## Repository map

| Path | What it is |
|------|------------|
| `backend/app/sim/rewind_sim.py` | Stdlib-only deterministic simulator and invariant checker. The same file runs in Archil forks and in the backend. |
| `backend/app/services/` | Ledger and commit, dependency graph, detector, planner, simulator orchestration, policy engine, approvals, memory learning, agents, demo |
| `backend/app/integrations/` | Provider interfaces, live adapters (Archil, Cognee, Gemini, Nimble), LOCAL fallbacks, MongoDB adapter |
| `backend/app/routes/api.py` | REST + SSE API (contract in [docs/API_CONTRACT.md](docs/API_CONTRACT.md)) |
| `frontend/` | Operations dashboard |
| `docs/research/` | Verified SDK briefs written while building |
| `scripts/` | MongoDB install/start, backend runner, benchmark |

## What this is not

Rewind does not claim:

- production readiness
- complete financial or regulatory compliance
- global novelty

The demo authentication is minimal:

- An admin token protects policy changes.
- Approvals are recorded under an approver role, not a real identity provider.
- The evidence issuer is a synthetic HMAC-signed feed.
