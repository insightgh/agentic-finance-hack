# Rewind API contract (v1)

Base URL: `http://localhost:8000` (Vite dev server proxies `/api` → backend).
All money is **integer cents** (`*_cents`). All dates are ISO strings. Every endpoint that returns tenant data takes `tenant_id` (query param for GET, JSON body for POST). Tenants: `acme` (autonomy-oriented) and `borealis` (conservative).

Status colours used by the UI:
- red = `invalidated` / `affected` / FAIL
- amber = `pending` / REVIEW / AWAITING_APPROVAL
- green = `repaired` / PASS / RECOVERED
- blue/neutral = `normal`, `evidence`

---

## GET /api/health
```json
{
  "status": "ok",
  "app_env": "development",
  "demo_mode": true,
  "providers": {
    "database":  {"name": "mongodb", "mode": "LIVE", "target": "Local replica set rs0", "detail": "transactions supported", "latency_ms": 2},
    "memory":    {"name": "cognee",  "mode": "LIVE|LOCAL|UNCONFIGURED|ERROR", "target": "...", "detail": "..."},
    "sandbox":   {"name": "archil",  "mode": "LIVE|LOCAL|UNCONFIGURED|ERROR", "target": "...", "detail": "..."},
    "reasoning": {"name": "gemini",  "mode": "LIVE|LOCAL|UNCONFIGURED|ERROR", "target": "gemini-2.5-flash", "detail": "..."}
  },
  "change_stream": {"active": true, "detail": "watching evidence inserts"}
}
```
`mode`: `LIVE` = real provider call succeeded; `LOCAL` = clearly-labelled local fallback in use; `UNCONFIGURED` = no credentials; `ERROR` = configured but failing. `name` for a LOCAL fallback is e.g. `"local-memory"`, `"local-subprocess"`, `"deterministic-reasoner"`.

## GET /api/tenants
```json
[
  {"tenant_id": "acme", "name": "Acme Finance Operations", "profile": "AUTONOMY", "state_version": 7,
   "policy": {"policy_id": "POL-acme-v1", "autonomous_reallocation_limit_cents": 10000000, "refunds_require_approval": true,
              "ambiguous_evidence_requires_approval": true, "can_cancel_pending_reminders": true,
              "approver_role": "controller", "version": 1, "updated_at": "..."}},
  {"tenant_id": "borealis", "name": "Borealis Industrial Supply", "profile": "CONSERVATIVE", "state_version": 7,
   "policy": {"autonomous_reallocation_limit_cents": 1000000, "approver_role": "director", "...": "..."}}
]
```

## GET /api/ledger?tenant_id=acme
```json
{
  "tenant_id": "acme", "state_version": 7, "as_of": "2026-12-05",
  "invoices": [{"invoice_id": "INV-1042", "customer_id": "CUST-MERIDIAN", "customer_name": "Meridian Technologies",
                "original_amount_cents": 6000000, "outstanding_amount_cents": 0, "currency": "USD",
                "issue_date": "2026-11-20", "due_date": "2027-01-04", "status": "OPEN|OVERDUE|PAID|PARTIALLY_PAID",
                "days_past_due": 0, "version": 2}],
  "payments": [{"payment_id": "PAY-9001", "customer_id": "CUST-MERIDIAN", "amount_cents": 6000000, "currency": "USD",
                "received_at": "2026-12-05T09:14:00Z", "original_memo": "December enterprise services.",
                "allocated_cents": 6000000, "unapplied_cents": 0, "status": "APPLIED|UNAPPLIED|PARTIALLY_APPLIED"}],
  "allocations": [{"allocation_id": "ALLOC-...", "payment_id": "PAY-9001", "invoice_id": "INV-1042", "amount_cents": 6000000,
                   "kind": "APPLICATION|REVERSAL", "status": "ACTIVE|REVERSED|POSTED", "reversal_of": null, "reversed_by": null,
                   "incident_id": null, "created_by": "accounting-agent", "created_at": "..."}],
  "journal_entries": [{"journal_entry_id": "JE-...", "entry_type": "INVOICE_ISSUED|PAYMENT_RECEIPT|PAYMENT_APPLICATION|APPLICATION_REVERSAL|REFUND",
                       "debit_lines": [{"account": "UNAPPLIED_CASH:PAY-9001", "amount_cents": 6000000}],
                       "credit_lines": [{"account": "ACCOUNTS_RECEIVABLE:INV-1042", "amount_cents": 6000000}],
                       "currency": "USD", "reference_payment_id": "PAY-9001", "reference_invoice_id": "INV-1042",
                       "compensates_entry_id": null, "incident_id": null, "created_at": "...", "idempotency_key": "..."}],
  "collection_actions": [{"collection_action_id": "COL-...", "invoice_id": "INV-1047", "customer_id": "CUST-MERIDIAN",
                          "action_type": "PAYMENT_REMINDER", "status": "PENDING|CANCELED|SENT", "scheduled_for": "2026-12-06T15:00:00Z",
                          "amount_cents": 6000000, "created_by": "collections-agent", "canceled_by_incident": null,
                          "message_preview": "Reminder: INV-1047 ... (synthetic — never sent)"}],
  "forecast": {"forecast_id": "FC-...", "version": 2, "generated_by": "treasury-agent", "as_of": "2026-12-05",
               "lines": [{"invoice_id": "INV-1047", "expected_date": "2026-12-26", "amount_cents": 6000000,
                          "confidence_bps": 7000, "weighted_cents": 4200000, "basis": "OVERDUE_RISK|DUE_DATE"}],
               "total_expected_cents": 6000000, "weighted_expected_cents": 4200000,
               "buckets": [{"label": "0-30 days", "amount_cents": 6000000, "weighted_cents": 4200000},
                           {"label": "31-60 days", "amount_cents": 0, "weighted_cents": 0}]},
  "forecast_history": [ /* previous forecasts, same shape, newest first */ ],
  "summary": {"cash_received_cents": 6000000, "outstanding_receivables_cents": 6000000, "unapplied_cash_cents": 0,
              "misallocated_cents": 6000000, "incidents_total": 1, "incidents_open": 1, "human_interventions": 0,
              "lessons_learned": 0, "journal_entry_count": 4}
}
```

## GET /api/dependencies?tenant_id=acme[&incident_id=INC-...]
```json
{
  "nodes": [{"id": "MEM-acme-meridian-heuristic", "type": "memory|evidence|agent_action|allocation|invoice|payment|journal_entry|collection_action|forecast|incident|recovery|lesson",
             "label": "Outdated heuristic", "subtitle": "Meridian → first enterprise invoice",
             "status": "normal|affected|invalidated|pending|repaired|evidence",
             "data": {"any": "entity fields + explanation"}}],
  "edges": [{"id": "e1", "source": "MEM-...", "target": "ACT-...", "relationship": "MEMORY_INFLUENCED_ACTION", "status": "normal|affected|repaired"}],
  "root_ids": ["MEM-acme-meridian-heuristic"],
  "traversal": {"method": "$graphLookup", "max_depth": 6, "visited": 12}
}
```

## GET /api/incidents?tenant_id=acme
Array of `Incident` (newest first).

`Incident`:
```json
{"incident_id": "INC-acme-0001", "tenant_id": "acme", "incident_type": "PAYMENT_MISALLOCATION",
 "status": "DETECTED|INVESTIGATING|IMPACT_TRACED|PLANNING|SIMULATING|VALIDATING|EXECUTING|AWAITING_APPROVAL|MEMORY_UPDATING|RECOVERED|FAILED|STALE_STATE|INSUFFICIENT_EVIDENCE|REJECTED|MEMORY_SYNC_PENDING",
 "payment_id": "PAY-9001", "wrong_invoice_id": "INV-1042", "correct_invoice_id": "INV-1047",
 "root_memory_ids": ["MEM-..."], "evidence_ids": ["EV-..."], "affected_entity_ids": ["..."],
 "misallocated_amount_cents": 6000000, "selected_plan_id": "PLAN-...", "base_state_version": 7,
 "policy_decision": "AUTO_EXECUTE|REQUEST_CLARIFICATION|REQUIRE_APPROVAL|DENY|null",
 "stage_history": [{"status": "DETECTED", "at": "..."}],
 "created_at": "...", "resolved_at": null}
```

## GET /api/incidents/{incident_id}?tenant_id=acme
```json
{
  "incident": { /* Incident */ },
  "evidence": [{"evidence_id": "EV-...", "source_type": "BANK_REMITTANCE|PAYMENT_MEMO", "source_identifier": "synthetic-bank-remittance-feed",
                "verified": true, "verification": "HMAC-SHA256 signature valid (trusted synthetic issuer)",
                "content": {"payment_id": "PAY-9001", "customer_id": "CUST-MERIDIAN", "invoice_id": "INV-1047", "amount_cents": 6000000,
                            "currency": "USD", "note": "..."}, "content_hash": "sha256...", "received_at": "..."}],
  "investigation": {"provider": "gemini|deterministic-reasoner", "mode": "LIVE|LOCAL",
                    "summary": "...", "suspected_cause": "...", "suspected_memory_ids": ["MEM-..."],
                    "contradiction": {"field": "invoice_id", "current_value": "INV-1042", "verified_value": "INV-1047"},
                    "retrieved_memories": [{"memory_id": "MEM-...", "content": "...", "status": "ACTIVE|SUPERSEDED|...", "provider": "cognee", "score": 0.82}],
                    "uncertainties": ["..."]},
  "blast_radius": {"root_node_ids": ["MEM-..."],
                   "affected": [{"node_id": "INV-1047", "type": "invoice", "label": "INV-1047 still marked overdue",
                                 "impact_class": "MISALLOCATED_AMOUNT|INCORRECT_STATUS|ACCOUNTING_ENTRY|PENDING_ACTION|INCORRECT_FORECAST",
                                 "amount_cents": 6000000, "path": ["MEM-...", "ACT-...", "INV-1047"]}],
                   "misallocated_amount_cents": 6000000, "potential_exposure_cents": 6000000, "realized_loss_cents": 0,
                   "forecast_impact": {"before_weighted_cents": 4200000, "corrected_weighted_cents": 5700000, "timing_shift": "..."},
                   "naive_sum_cents": 18000000, "dedup_basis": "PAY-9001", "traversal_method": "$graphLookup"},
  "plans": [ /* RecoveryPlan */ ],
  "policy": {"decision": "AUTO_EXECUTE|REQUEST_CLARIFICATION|REQUIRE_APPROVAL|DENY", "plan_id": "PLAN-...",
             "reasons": ["..."], "tenant_policy": { /* policy */ },
             "preferences_retrieved": [{"memory_id": "...", "content": "...", "advisory_only": true}]},
  "approval": null,
  "execution": {"status": "COMMITTED|ALREADY_COMMITTED|FAILED", "transaction": "mongodb-multi-document",
                "state_version_before": 7, "state_version_after": 8, "journal_entries_added": ["JE-..."],
                "allocations_added": ["ALLOC-..."], "collection_actions_canceled": ["COL-..."], "forecast_id": "FC-...",
                "committed_at": "...", "duration_ms": 41, "result_state_hash": "...", "sandbox_hash_match": true},
  "memory_update": {"status": "SYNCED|PENDING|FAILED", "provider": "cognee|local-memory", "mode": "LIVE|LOCAL",
                    "lesson_memory_id": "MEM-...-lesson", "lesson": "...", "superseded_memory_ids": ["MEM-..."],
                    "improve_called": true, "attempts": 1, "last_error": null}
}
```

`RecoveryPlan`:
```json
{"plan_id": "PLAN-...", "incident_id": "INC-...", "label": "A|B|C|D", "strategy_name": "Naive reallocation",
 "source": "gemini|template", "rationale": "...",
 "operations": [{"type": "REVERSE_ALLOCATION|APPLY_PAYMENT|CANCEL_PENDING_REMINDER|RECALCULATE_FORECAST|REQUEST_CLARIFICATION|REQUEST_APPROVAL|PROPOSE_REFUND",
                 "allocation_id": "...", "payment_id": "...", "invoice_id": "...", "amount_cents": 6000000,
                 "collection_action_id": "...", "reason": "..."}],
 "plan_hash": "sha256...", "base_snapshot_hash": "sha256...",
 "simulation_provider": "archil|local-subprocess", "simulation_mode": "LIVE|LOCAL", "sandbox_id": "...", "baseline_id": "...",
 "validation_results": [{"code": "JOURNAL_BALANCED", "description": "...", "passed": true, "severity": "HARD|APPROVAL|INFO", "detail": "..."}],
 "hard_failures": 0, "verdict": "PASS|FAIL|REVIEW",
 "diff": {"invoices": [{"invoice_id": "INV-1042", "before": {"outstanding_amount_cents": 0, "status": "PAID"}, "after": {"outstanding_amount_cents": 6000000, "status": "OPEN"}}],
          "cash_before_cents": 6000000, "cash_after_cents": 6000000,
          "ar_before_cents": 6000000, "ar_after_cents": 6000000,
          "unapplied_before_cents": 0, "unapplied_after_cents": 0,
          "payment_allocated_after_cents": 6000000,
          "collections": [{"collection_action_id": "COL-...", "before": "PENDING", "after": "CANCELED"}],
          "forecast_before_weighted_cents": 4200000, "forecast_after_weighted_cents": 5700000,
          "journal_entries_added": [{"journal_entry_id": "...", "entry_type": "...", "debit_lines": [], "credit_lines": []}],
          "external_cash_movement_cents": 0},
 "estimated_cost_cents": 1100, "cost_breakdown": [{"item": "Journal adjustment", "cents": 500}],
 "requires_approval": false, "approval_reasons": [],
 "status": "CANDIDATE|REJECTED|SELECTED|EXECUTED|AWAITING_APPROVAL|NOT_SELECTED",
 "execution_duration_ms": 812, "result_state_hash": "sha256...",
 "authoritative_check": {"reexecuted": true, "result_hash_match": true},
 "uncertainties": [], "supporting_evidence_ids": [], "suspected_memory_ids": []}
```

`Approval`:
```json
{"approval_id": "APR-...", "tenant_id": "borealis", "incident_id": "INC-...", "plan_id": "PLAN-...", "plan_hash": "...",
 "state_version": 7, "amount_cents": 6000000, "required_role": "director",
 "status": "PENDING|APPROVED|REJECTED|EXPIRED|CONSUMED", "expires_at": "...", "created_at": "...",
 "question": "Approve reallocation of $60,000 from INV-1042 to INV-1047 based on verified remittance PAY-9001?",
 "reasons": ["Correction $60,000 exceeds autonomous limit $10,000 for tenant borealis"],
 "expected_outcome": ["INV-1042 reopens ...", "..."], "decided_by": null, "decided_at": null, "feedback_type": null}
```

## POST endpoints
- `POST /api/demo/reset` body `{"tenant_id": "acme"}` (omit → both synthetic tenants) → `{"ok": true, "tenants": ["acme"]}`
- `POST /api/demo/create-incident` body `{"tenant_id": "acme"}` → `{"payment_id": "PAY-9001", "allocation_id": "...", "agent_actions": [...], "state_version": 5}`
- `POST /api/demo/submit-evidence` body `{"tenant_id": "acme"}` → `{"evidence_id": "EV-...", "incident_id": "INC-...|null", "detection": "change_stream|direct"}` — recovery runs autonomously in the background; poll incident/events.
- `POST /api/approvals/{approval_id}/approve` body `{"tenant_id": "borealis", "approved_by": "director@borealis (demo)", "feedback_type": "ONE_TIME_APPROVAL|FACTUAL_CORRECTION|NOTIFICATION_PREFERENCE", "note": "..."}` → `{"approval": Approval, "incident": Incident}`
- `POST /api/approvals/{approval_id}/reject` body `{"tenant_id": "borealis", "rejected_by": "...", "reason": "..."}`
- `POST /api/demo/run-learning-test` body `{"tenant_id": "acme"}` → `LearningTestResult` (see below); runs synchronously (may take several seconds when providers are LIVE).
- `POST /api/memory/sync` body `{"tenant_id": "acme"}` → retries pending memory outbox.

`LearningTestResult`:
```json
{"run_id": "LRN-...", "tenant_id": "acme", "session_id": "sess-...", "memory_provider": "cognee", "memory_mode": "LIVE|LOCAL",
 "reasoning_provider": "gemini|deterministic-reasoner",
 "cases": [{"case_id": "PAY-9107", "description": "Ambiguous memo, verified remittance available",
            "payment": {"payment_id": "PAY-9107", "amount_cents": 4250000, "original_memo": "..."},
            "candidate_invoices": [{"invoice_id": "INV-2051", "amount_cents": 4250000, "due_date": "..."}],
            "baseline": {"decision": "APPLY", "invoice_id": "INV-2051", "correct": false, "memory_ids_used": ["MEM-...heuristic"], "rationale": "..."},
            "rewind":   {"decision": "APPLY|HOLD_UNAPPLIED", "invoice_id": "INV-2058", "correct": true,
                         "memory_ids_used": ["MEM-...lesson"], "ignored_memory_ids": ["MEM-...heuristic"], "evidence_ids_used": ["EV-..."],
                         "requested_clarification": false, "rationale": "...", "committed": true},
            "retrieved_memories": [{"memory_id": "...", "content": "...", "status": "ACTIVE|SUPERSEDED", "provider": "cognee", "score": 0.9}],
            "expected_invoice_id": "INV-2058"}],
 "summary": {"baseline_correct": 0, "rewind_correct": 2, "cases": 2}, "created_at": "..."}
```

## GET /api/events?tenant_id=acme[&incident_id=...][&after_seq=0]
```json
[{"seq": 12, "event_id": "EVT-...", "tenant_id": "acme", "incident_id": "INC-...", "ts": "...",
  "stage": "DETECTED|INVESTIGATING|...|null", "agent": "rewind|accounting|collections|treasury|policy|human|system",
  "type": "contradiction_detected|memory_retrieved|...", "title": "Contradictory remittance detected",
  "detail": "Verified remittance says INV-1047; allocation ALLOC-... points to INV-1042",
  "level": "info|success|warning|error", "data": {}}]
```
`GET /api/events/stream?tenant_id=acme` — Server-Sent Events, each `data:` is one event object (same shape).

## GET /api/memory?tenant_id=acme
```json
{"provider": {"name": "cognee", "mode": "LIVE", "dataset": "rewind_acme"},
 "records": [{"memory_id": "MEM-...", "tenant_id": "acme", "customer_id": "CUST-MERIDIAN", "memory_type": "HEURISTIC|LESSON|PREFERENCE",
              "content": "...", "status": "ACTIVE|UNVERIFIED|SUPERSEDED|INVALID", "superseded_by": null, "scope": {"customer_id": "...", "applies_to": "..."},
              "source_evidence_ids": [], "incident_id": null, "cognee_dataset": "rewind_acme", "cognee_reference": "...",
              "sync_status": "SYNCED|PENDING|FAILED", "can_authorize": false, "version": 1, "created_at": "..."}],
 "outbox": [{"outbox_id": "...", "status": "PENDING|DONE|FAILED", "retry_count": 0, "last_error": null, "incident_id": "..."}],
 "latest_learning_test": null}
```

## GET /api/metrics?tenant_id=acme
```json
{"tenant_id": "acme",
 "financial": {"cash_received_cents": 6000000, "outstanding_receivables_cents": 6000000, "misallocated_cents": 0, "amount_corrected_cents": 6000000},
 "behavior": {"incidents_total": 1, "incidents_recovered": 1, "autonomous_recoveries": 1, "human_interventions": 0,
              "plans_simulated": 3, "plans_rejected_by_invariants": 1, "lessons_learned": 1, "learning_tests": 1,
              "learning_correct_rate_baseline": 0.0, "learning_correct_rate_rewind": 1.0},
 "benchmark": null}
```
