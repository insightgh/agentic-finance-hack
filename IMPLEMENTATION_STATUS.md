# Implementation status

Last updated 2026-12-05. Hackathon prototype on synthetic data. Nothing here moves real money or sends real
messages. This file says what is implemented, what is verified live, and what is not done.

## Sponsor integrations: verified live on 2026-12-05

These were checked with the project's own keys.

| Provider | Status | What was verified live |
|----------|--------|------------------------|
| **MongoDB Atlas** | LIVE | Cluster on MongoDB 8.0. Multi-document transactions (snapshot / majority), `$graphLookup` blast radius, change stream on `evidence` inserts as the detection trigger, unique-index idempotency, optimistic `state_version`, transactional outbox. The demo runs on Atlas. |
| **Archil** | LIVE | One baseline sandbox (python:3.13) per incident. The stdlib simulator and sanitized snapshot are uploaded, the baseline is stopped, and one concurrent **fork per candidate plan** runs `rewind_sim.py`. Results come back and are re-validated by the backend (result hashes must match). Forks are deleted, then the baseline. Real sandbox IDs are shown per plan. Sandboxes have **deny-all network egress** and receive no credentials (both verified). A leftover sweep runs at startup. |
| **Cognee Cloud** | LIVE | One dataset per tenant (`rewind_<tenant>`), always scoped. Verified memories are written with `remember`. `recall` runs before allocation decisions and investigations. The lesson is stored, a supersession note is written for the old heuristic, and `improve` is called. Memory status is never shown as SYNCED when a provider call failed: it shows `SYNCED_PARTIAL` or `MEMORY_SYNC_PENDING`, with retry. The instance URL was discovered from the key through the Cognee platform API. |
| **Gemini 4 Hydrogen** | LIVE | Uses the **Interactions API** (`client.interactions.create`) with a JSON-schema `response_format` and `thinking_level=low`. It handles investigation, plan proposals, allocation decisions, lesson drafting and selection rationale. Measured about 4–7 s per structured call. The older `generate_content` path took about 49 s. Timeouts and 503s on the free tier fall back to the deterministic reasoner **per call**, and the fallback is labelled in the incident and event feed. |
| **Gemini Decision 1** | LIVE (advisory) | `v1beta` `client.decisions.create(model="gemini-decision-1")` scores the selected plan: a `noul` within-policy probability plus a `choice` approval route with per-route probabilities, in about 0.2–0.3 s. The real numbers are shown in the Policy panel and event feed. **It can only escalate** (route `block`, or human_review ≥ 0.70) and can never approve. Calibration is **not** validated on our data, and the UI says so. Observed: acme → auto_execute 0.99, borealis → human_review 0.99, matching the deterministic policy. |
| **Nimble** | LIVE (keyless) | Fetches `/v2/extract` from two official sources: the NY Fed SOFR JSON (live 3.93%, effective 2026-12-03) and the Federal Reserve K.8 holiday table. Both are parsed locally and **pinned into the simulation snapshot** with URL, fetch time, content hash and Nimble task id. SOFR sets the refund strategy's cost of capital. The holiday calendar rolls forecast settlement dates to the next business day. **The provided `NIMBLE_API_KEY` is rejected by Nimble (HTTP 401 "Invalid API key")**, so the adapter uses Nimble's documented keyless Extract mode and says so in health and in every pinned record. |

Every provider has a labelled LOCAL fallback: `local-memory`, `local-subprocess` (APFS clones), `deterministic-reasoner`,
`local-market-defaults`. `/api/health` and the header pills report LIVE / LOCAL / UNCONFIGURED / ERROR truthfully.

## Verified end-to-end runs on live providers

These ran against the live backend on Atlas, Archil, Cognee, Gemini, Nimble and Decision 1.

- **acme (autonomous policy):**
  - Path: create incident → verified remittance → change-stream detection → investigation → `$graphLookup` blast radius ($60,000 deduplicated vs $180,000 naive) → plans simulated in 4 Archil forks.
  - Result: compensating plan PASS, naive and partial plans FAIL, refund plan FAIL or REVIEW → Decision 1 auto_execute 0.99 → atomic commit → lesson written to Cognee and heuristic superseded → **RECOVERED**.
- **borealis (conservative policy):**
  - Path: same flow → AWAITING_APPROVAL with a director approval request bound to plan hash and state version (Decision 1 independently routed human_review 0.99) → approve → commit → **RECOVERED**.
  - Approval state: CONSUMED. A replayed approve returns `409 approval is CONSUMED`.
  - Ledger afterwards: misallocated $0, unapplied cash $0.
- **acme re-run** after the Gemini hard deadline and circuit breaker were added: **RECOVERED in 102 s** end to end.
- **Learning test:** results are in the "Learning test (live)" section below.

## Learning test (live)

Run `LRN-1df4889b` on tenant acme, using live Cognee Cloud memory (`MEMORY_MODE=LIVE`). This was after the acme
incident above had stored its lesson `MEM-acme-lesson-0001`. Two new, unseen payments were decided twice: once by
the baseline agent with no memory, and once by Rewind with Cognee recall.

| Case | Baseline (no memory) | Rewind (Cognee recall) |
|------|----------------------|------------------------|
| PAY-9107 | APPLY → INV-2051 ✗ | APPLY → INV-2058 ✓ (uses `MEM-acme-lesson-0001` and verified evidence `EV-83dea5f2d3`) |
| PAY-9112 | APPLY → INV-2063 ✗ | HOLD_UNAPPLIED ✓ (no trusted evidence, so the lesson says hold) |
| **Score** | **0/2** | **2/2** |

Gemini was rate-limited (free tier) during this run. The decision text therefore came from the labelled deterministic
reasoner, and the run record says `reasoning_mode: ERROR`. The improvement comes from the recalled Cognee memory,
not from Gemini. This is two cases on synthetic data, not a statistical result.

## Gemini reliability safeguards

- **Hard deadline:** every Interactions call runs on a worker pool with a wall-clock deadline of `GEMINI_TIMEOUT_S + 2`
  seconds. A free-tier 429 had once hung the SDK for over 8 minutes; this deadline stops that.
- **Circuit breaker:** a timeout, 429, 503 or `RESOURCE_EXHAUSTED` opens a 90 s breaker. While it is open, calls go
  straight to the deterministic reasoner, and each fallback records why ("circuit open for Ns after: …").

## Tests

`cd backend && ../.venv/bin/python -m pytest -q` gives **220 passed, 2 skipped**. The skips are opt-in `-m live` tests.

- The suite runs on the local replica set (`rewind_test`) with LOCAL providers forced by `tests/conftest.py`.
- Live adapter tests (`-m live`) were run separately for Cognee Cloud (passed).
- Archil, Nimble and Gemini were exercised live via smoke scripts and the end-to-end runs above.
- Coverage includes:
  - accounting invariants and compensating entries
  - idempotency and concurrent commits
  - stale state
  - plan-hash binding
  - scoped and expiring single-use approvals
  - the policy matrix (two tenants)
  - learning can't escalate privileges
  - tenant isolation
  - dependency graph / blast radius
  - memory lifecycle
  - simulator determinism and sandbox-result mismatch rejection
  - provider adapters (mocked HTTP and fake SDKs)
  - regression tests for every defect found in the adversarial review

## Adversarial review: 13 confirmed defects, all fixed with regression tests

Highlights:

1. Incomplete or over-scoped plans could pass. New hard invariants were added:
   - `VERIFIED_ALLOCATION_APPLIED`
   - `REMINDER_CANCELLATION_JUSTIFIED`
   - `PLAN_SCOPE`
2. Double allocation of one payment under concurrency is now rejected inside the transaction.
3. A remittance whose amount, customer or currency doesn't match the payment now ends in INSUFFICIENT_EVIDENCE.
4. A commit-time approval or authorization failure no longer strands an incident. Approve and reject use compare-and-set.
5. The guardrail's unique-match check is now tied to the chosen invoice.
6. Refund or REVIEW verdicts always require approval.

The rest: memory-sync retry, post-commit failure handling, event ordering, a demo-only reset guard, an admin-protected
market refresh, overdue partial payments, and honest partial memory sync.

## Benchmark

`scripts/run_benchmark.py` runs 36 generated scenarios × 3 arms with the deterministic simulator and LOCAL reasoner;
`--live` runs a small live sample. Results, including failures, are in [benchmark/results.md](benchmark/results.md).
These are synthetic-distribution numbers, not real-world accuracy.

Latest run: `BENCH-20261205-191954-316f38` (seed 7, 281 s, on Atlas with LOCAL reasoning and memory). Arms: Baseline A
(legacy agent), Baseline B (guarded, no lessons), Rewind (guarded + recovery + lessons).

| Metric | Baseline A | Baseline B | Rewind |
|--------|-----------|--------------|--------|
| Decision accuracy (eval set) | 10/24 | 10/24 | **22/24** |
| Incorrect allocation rate (eval set) | 12/24 | 4/24 | 4/24 |
| Financial amount corrected | $0.00 | $0.00 | $119,147.82 |
| Residual misallocated amount at end of run | $558,516.66 | $210,639.84 | $91,492.02 |
| Active allocations contradicting verified remittances | 17 | 9 | 2 |
| Accounting invariant violations | 0 | 0 | 0 |

Rewind still ends with 2 contradicting allocations and $91k misallocated; the benchmark reports this as is. The
results file also lists open probe findings. One example: the blast-radius figure can overcount
`misallocated_amount_cents` when several payments share one heuristic. Another: initial cash application is not
gated by the tenant autonomy limit. Both are known and not yet fixed.

## Known limitations

- **Gemini free-tier latency:** timeouts and 503s happen. Those calls fall back to the deterministic reasoner and are
  labelled as fallbacks. One live recovery takes about 1.5–3.5 minutes end to end; most of that is Gemini and
  Cognee `remember` (about 9 s per write).
- **Gemini may propose extra plans:** besides the three templates it may propose more, so plan labels (A–D) vary by
  run. Every plan goes through the same deterministic validation.
- **Nimble key:** the provided key is invalid, so Nimble runs keyless (documented, rate-limited). Paid-only endpoints
  (Agents, Usage) are not used.
- **Decision 1 calibration:** the probabilities are the model's own. Rewind uses them for escalation only and has
  not validated their calibration.
- **Demo authentication:** approvals record a role, not a real identity. Policy changes and the market refresh need
  a static admin token. The evidence issuer is a synthetic HMAC-signed feed.
- **Not used:** voice (Gemini Live), offline Gemma, and Gemini Embedding 2 are deliberately not used. Memory and
  self-improvement were prioritised.
- **Single process:** one uvicorn worker. The change-stream watcher and background recoveries run in-process.
- **No claims:** this is not production-ready and makes no claim of financial or regulatory compliance or of novelty.

## Not done / next steps

- A real identity provider for approvers.
- Per-tenant Cognee users on a self-hosted deployment. Cloud mode isolates tenants by dataset.
- Streaming the dashboard over SSE. The backend supports it; the UI polls.
- Calibration study for Decision 1 scores on labelled historical incidents.
