# Rewind — 3-minute demo script

Setup (before you present):

- The backend is on `:8000` and the dashboard on `:5173`.
- Every provider pill in the header is green (LIVE), or you are ready to say plainly which ones are LOCAL.
- Click **Reset demo** for tenant **acme**.
- `DEMO_STEP_DELAY_MS=700` paces the stages so the audience can follow them. Set it to `0` for speed runs.

---

### 0:00 — The problem (20 s)

> "Finance agents run on memory. When a memory is wrong, the damage doesn't stay in one place. It spreads into
> collections, forecasts and the ledger. Today most teams find out weeks later and fix it by hand. Rewind finds
> it, fixes it safely and makes sure it doesn't happen again."

Point at the header pills: **MongoDB Atlas, Archil, Cognee, Nimble, Gemini**, each with its truthful mode.

### 0:20 — Cause the mistake (30 s)

Click **1 · Create incident**.

- PAY-9001 for $60,000 arrives with the memo *"December enterprise services"*. Two Meridian invoices match it.
- The **accounting agent v0** recalls the unverified heuristic *"Meridian payments go to INV-1042"* from memory
  and applies the cash there.
- In the activity feed, the **collections agent** queues a reminder on INV-1047 and the **treasury agent**
  books a wrong forecast.
- The ledger panel shows INV-1042 PAID and INV-1047 still overdue.

> "Every agent did its job. The problem is upstream, in memory."

### 0:50 — The truth arrives (20 s)

Click **2 · Deliver verified remittance**.

- The trusted, HMAC-signed bank feed says PAY-9001 was for **INV-1047**.
- Note that nobody clicked "recover". A **MongoDB change stream** on the evidence collection detected the
  contradiction. The incident card shows `detection: change_stream`.

### 1:10 — Recovery, live (60 s)

Narrate the state machine as it advances.

- **Impact traced.**
  - The dependency graph lights up: allocation → INV-1042/INV-1047 → reminder → forecast.
  - The blast radius is **$60,000**, not the naive $180,000. *"`$graphLookup` walks the real causal edges,
    and we dedupe by money, not by node."*
- **Planning.** At least three strategies appear: naive, compensating and refund. Gemini sometimes adds a
  fourth, so the letters (A–D) change between runs. Refer to plans **by strategy name**, not by letter.
- **Simulating.**
  - Each plan gets its own **Archil fork** of one baseline disk.
  - Show the real environment IDs and timings on each plan card.
  - *"The simulator runs inside the fork. Then our backend re-runs it and compares the result hashes. The
    sandbox is never the authority."*
- **Validating.**
  - **Naive fails**: it would over-allocate the payment and leave the reminder live.
  - **Refund** fails or needs approval because it moves external cash.
  - **Compensating passes** every invariant at the lowest cost.
  - The cost line shows the live SOFR rate pulled through **Nimble** and pinned into the snapshot with its
    source and hash.
- **Risk gate.**
  - The Policy panel shows the **Gemini Decision 1** card: within-policy probability and route probabilities
    (acme: auto_execute ≈ 0.99).
  - *"Decision 1 can only escalate to a human, never approve. These are the model's own probabilities; we
    haven't validated their calibration, and the card says so."*
  - On borealis the same card routes to human_review, matching the $10k deterministic limit.
- **Executing.**
  - One MongoDB transaction writes a compensating entry (history preserved), the new allocation, the
    cancelled reminder and the new forecast.
  - The ledger flips: INV-1047 PAID, INV-1042 open, unapplied cash $0.

### 2:10 — It learns (30 s)

- **Memory updating.**
  - A verified lesson is written to **Cognee**: *"For Meridian, prefer verified remittance; hold if
    ambiguous."*
  - The old heuristic is superseded. Show the memory panel with the lesson ACTIVE and the heuristic
    SUPERSEDED, and the provider receipt.
- Click **3 · Run learning test**. Two new Meridian payments the system has never seen:

  | Agent                  | Payment with verified remittance | Ambiguous payment          |
  |------------------------|----------------------------------|----------------------------|
  | Legacy agent           | wrong invoice                    | wrong invoice              |
  | Rewind-guarded agent   | applies it correctly             | **holds as unapplied cash** and asks |

  The guarded agent recalled the lesson from Cognee in a brand-new session.

> "It didn't just fix the ledger. It fixed the reason the ledger broke."

### 2:40 — Per-client boundaries (20 s)

- Switch the tenant to **borealis** (conservative policy: $10k autonomy). Run steps 1–2.
- Recovery stops at **AWAITING_APPROVAL** with a scoped, expiring approval request. It is bound to the plan
  hash and the state version.
- Click **Approve as director**. The plan executes, and the approval is consumed and can't be replayed.

> "Same agent, different client, different authority. And learning can never quietly raise its own limits."

---

## If something goes wrong on stage

- **A provider shows ERROR or LOCAL.**
  - The demo still runs on honest fallbacks, and the UI says so. On the free tier, Gemini calls may time
    out or hit a rate limit. Those steps show *deterministic-reasoner (fallback)* in the event feed. A 90 s
    circuit breaker then skips Gemini so the run doesn't stall.
  - Do not describe local runs as Archil, Cognee or Nimble activity.
- **The recovery looks stuck.** Check `GET /api/incidents/<id>` for `state` and `error`.
  - `STALE_STATE` means the ledger changed underneath the plan. Reset and rerun.
- **You need to rerun from scratch.** Click **Reset demo**. Reset only deletes synthetic data for that tenant.
