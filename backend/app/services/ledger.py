"""Authoritative ledger operations on MongoDB.

- Integer cents everywhere.
- Journal entries are append-only; corrections are compensating entries.
- Tenant-level `state_version` provides optimistic concurrency: a recovery plan simulated
  against version N can only commit if the tenant is still at version N.
- Recovery commits run in a single multi-document transaction and re-execute the plan
  with the trusted simulator against the authoritative snapshot read inside that transaction.
"""
from __future__ import annotations

import time
import uuid
from typing import Any


from app.config import get_settings
from app.integrations.mongodb_adapter import get_db, iso, run_transaction, strip_id, utcnow
from app.sim import rewind_sim as sim
from app.services import events

SNAPSHOT_INVOICE_FIELDS = ("invoice_id", "customer_id", "currency", "original_amount_cents", "outstanding_amount_cents",
                           "issue_date", "due_date", "status")
SNAPSHOT_PAYMENT_FIELDS = ("payment_id", "customer_id", "currency", "amount_cents", "received_at", "refunded_cents")
SNAPSHOT_ALLOCATION_FIELDS = ("allocation_id", "payment_id", "invoice_id", "amount_cents", "kind", "status", "reversal_of",
                              "reversed_by", "incident_id")
SNAPSHOT_JE_FIELDS = ("journal_entry_id", "entry_type", "currency", "debit_lines", "credit_lines", "reference_payment_id",
                      "reference_invoice_id", "compensates_entry_id", "allocation_id", "incident_id", "idempotency_key")
SNAPSHOT_COLLECTION_FIELDS = ("collection_action_id", "invoice_id", "customer_id", "status", "action_type", "amount_cents",
                              "canceled_by_incident")
SNAPSHOT_FORECAST_FIELDS = ("forecast_id", "as_of", "lines", "total_expected_cents", "weighted_expected_cents", "buckets")


# Mirrors recovery_orchestrator.TERMINAL (imported there from here would be circular).
TERMINAL_INCIDENT_STATUSES = frozenset({"RECOVERED", "FAILED", "STALE_STATE", "REJECTED", "INSUFFICIENT_EVIDENCE"})


class StaleStateError(RuntimeError):
    pass


class CommitRejected(RuntimeError):
    pass


def as_of() -> str:
    return get_settings().scenario_date


def _pick(doc: dict, fields) -> dict:
    out = {}
    for f in fields:
        if f in doc:
            out[f] = doc[f]
        elif f in ("refunded_cents",):
            continue
        else:
            out[f] = None
    return out


# ---------------------------------------------------------------------------- state version
def get_state_version(tenant_id: str, session=None) -> int:
    t = get_db().tenants.find_one({"tenant_id": tenant_id}, {"state_version": 1}, session=session)
    if t is None:
        raise KeyError(f"unknown tenant {tenant_id}")
    return int(t.get("state_version", 0))


def bump_state_version(tenant_id: str, session=None, expected: int | None = None) -> int:
    q: dict[str, Any] = {"tenant_id": tenant_id}
    if expected is not None:
        q["state_version"] = expected
    doc = get_db().tenants.find_one_and_update(q, {"$inc": {"state_version": 1}, "$set": {"updated_at": utcnow()}},
                                               return_document=True, session=session)
    if doc is None:
        raise StaleStateError(f"tenant {tenant_id} state version is no longer {expected}")
    return int(doc["state_version"])


# ---------------------------------------------------------------------------- snapshot
def current_forecast(tenant_id: str, session=None) -> dict | None:
    return get_db().cash_forecasts.find_one({"tenant_id": tenant_id, "status": "CURRENT"}, session=session)


def build_snapshot(tenant_id: str, context: dict | None = None, session=None) -> dict:
    """Canonical, sanitized snapshot of the tenant's financial state (no credentials, no Mongo ids)."""
    db = get_db()
    tenant = db.tenants.find_one({"tenant_id": tenant_id}, session=session)
    policy = db.policies.find_one({"tenant_id": tenant_id, "status": "ACTIVE"}, session=session) or {}
    invoices = [_pick(d, SNAPSHOT_INVOICE_FIELDS) for d in db.invoices.find({"tenant_id": tenant_id}, session=session).sort("invoice_id", 1)]
    payments = []
    for d in db.payments.find({"tenant_id": tenant_id}, session=session).sort("payment_id", 1):
        p = _pick(d, SNAPSHOT_PAYMENT_FIELDS)
        if not p.get("refunded_cents"):
            p.pop("refunded_cents", None)
        payments.append(p)
    allocations = [_pick(d, SNAPSHOT_ALLOCATION_FIELDS) for d in
                   db.payment_allocations.find({"tenant_id": tenant_id}, session=session).sort("allocation_id", 1)]
    journal = [_pick(d, SNAPSHOT_JE_FIELDS) for d in
               db.journal_entries.find({"tenant_id": tenant_id}, session=session).sort("journal_entry_id", 1)]
    cols = [_pick(d, SNAPSHOT_COLLECTION_FIELDS) for d in
            db.collection_actions.find({"tenant_id": tenant_id}, session=session).sort("collection_action_id", 1)]
    fc = current_forecast(tenant_id, session=session)
    return {
        "schema": sim.SNAPSHOT_SCHEMA,
        "tenant_id": tenant_id,
        "state_version": int(tenant.get("state_version", 0)),
        "as_of": as_of(),
        "currency": "USD",
        "invoices": invoices,
        "payments": payments,
        "allocations": allocations,
        "journal_entries": journal,
        "collection_actions": cols,
        "forecast": _pick(fc, SNAPSHOT_FORECAST_FIELDS) if fc else None,
        "policy": {k: policy.get(k) for k in ("policy_id", "version", "autonomous_reallocation_limit_cents",
                                              "refunds_require_approval", "ambiguous_evidence_requires_approval",
                                              "can_cancel_pending_reminders")},
        "context": context or {},
    }


# ---------------------------------------------------------------------------- primitive writes used by agents/seed
def post_journal_entry(tenant_id: str, je: dict, session=None) -> dict:
    d = sum(l["amount_cents"] for l in je["debit_lines"])
    c = sum(l["amount_cents"] for l in je["credit_lines"])
    if d != c or d <= 0:
        raise CommitRejected(f"unbalanced journal entry {je.get('journal_entry_id')}: {d} != {c}")
    for l in je["debit_lines"] + je["credit_lines"]:
        if not isinstance(l["amount_cents"], int) or isinstance(l["amount_cents"], bool) or l["amount_cents"] <= 0:
            raise CommitRejected("journal lines must be positive integer cents")
    doc = {"tenant_id": tenant_id, "currency": "USD", "compensates_entry_id": None, "incident_id": None,
           "allocation_id": None, "reference_invoice_id": None, "reference_payment_id": None,
           "created_at": utcnow(), **je}
    get_db().journal_entries.insert_one(doc, session=session)
    return doc


def add_dependency(tenant_id: str, from_id: str, from_type: str, to_id: str, to_type: str, rel: str, session=None,
                   incident_id: str | None = None) -> None:
    # Upsert on the unique key instead of insert+catch: inside a multi-document transaction a
    # DuplicateKeyError aborts the whole transaction server-side, so it must never be raised.
    key = {"tenant_id": tenant_id, "from_node_id": from_id, "to_node_id": to_id, "relationship_type": rel}
    get_db().dependencies.update_one(
        key,
        {"$setOnInsert": {**key, "from_type": from_type, "to_type": to_type, "incident_id": incident_id,
                          "created_at": utcnow()}},
        upsert=True, session=session,
    )


def write_forecast(tenant_id: str, forecast: dict, generated_by: str, session=None, incident_id: str | None = None,
                   basis_note: str = "") -> dict:
    db = get_db()
    prev = db.cash_forecasts.find_one({"tenant_id": tenant_id, "status": "CURRENT"}, session=session)
    version = (prev["version"] + 1) if prev else 1
    if prev:
        db.cash_forecasts.update_one({"_id": prev["_id"]}, {"$set": {"status": "SUPERSEDED", "superseded_at": utcnow()}},
                                     session=session)
    doc = {"tenant_id": tenant_id, "version": version, "status": "CURRENT", "generated_by": generated_by,
           "incident_id": incident_id, "basis_note": basis_note, "created_at": utcnow(),
           **{k: forecast[k] for k in SNAPSHOT_FORECAST_FIELDS}}
    db.cash_forecasts.insert_one(doc, session=session)
    return doc


def recompute_invoice_statuses(tenant_id: str, session=None) -> None:
    db = get_db()
    for inv in db.invoices.find({"tenant_id": tenant_id}, session=session):
        st = sim.invoice_status(inv, as_of())
        if st != inv.get("status"):
            db.invoices.update_one({"_id": inv["_id"]}, {"$set": {"status": st}}, session=session)


# ---------------------------------------------------------------------------- authoritative recovery commit
def commit_plan(tenant_id: str, incident: dict, plan: dict, *, approval: dict | None = None,
                authorize: callable = None) -> dict:
    """Atomically apply a validated recovery plan.

    Inside one transaction: idempotency check, optimistic state-version check, authoritative
    snapshot rebuild + hash check, independent re-execution with the trusted simulator, hard
    invariant check, sandbox-result cross-check, policy re-check, then append-only writes,
    state-version bump, recovery execution record and the transactional memory outbox entry.
    """
    db = get_db()
    incident_id = incident["incident_id"]
    t0 = time.perf_counter()

    def txn(session):
        existing = db.recovery_executions.find_one({"tenant_id": tenant_id, "incident_id": incident_id}, session=session)
        if existing:
            out = strip_id(existing)
            out["status"] = "ALREADY_COMMITTED"
            return out
        version = get_state_version(tenant_id, session=session)
        if version != plan["base_state_version"]:
            raise StaleStateError(f"plan simulated at state version {plan['base_state_version']} but tenant is at {version}")
        snapshot = build_snapshot(tenant_id, context=plan["snapshot_context"], session=session)
        snap_hash = sim.snapshot_hash(snapshot)
        if snap_hash != plan["base_snapshot_hash"]:
            raise StaleStateError("authoritative snapshot hash differs from the simulated baseline")
        result = sim.simulate(snapshot, {"plan_id": plan["plan_id"], "incident_id": incident_id,
                                         "operations": plan["operations"], "plan_hash": plan["plan_hash"]})
        if not result.get("ok") or result["hard_failures"]:
            failed = [r["code"] for r in result.get("validation_results", []) if r["severity"] == "HARD" and not r["passed"]]
            raise CommitRejected(f"authoritative re-execution failed hard invariants: {failed}")
        if plan.get("result_state_hash") and plan["result_state_hash"] != result["result_state_hash"]:
            raise CommitRejected("sandbox result hash does not match authoritative re-execution")
        if authorize is not None:
            authorize(session, result)  # raises if not authorized

        now = utcnow()
        delta = result["delta"]
        for je in delta["new_journal_entries"]:
            post_journal_entry(tenant_id, {**je, "created_by": "rewind-recovery-agent"}, session=session)
        for a in delta["new_allocations"]:
            db.payment_allocations.insert_one({"tenant_id": tenant_id, **a, "created_by": "rewind-recovery-agent",
                                               "created_at": now}, session=session)
        for u in delta["allocation_updates"]:
            r = db.payment_allocations.update_one(
                {"tenant_id": tenant_id, "allocation_id": u["allocation_id"], "status": "ACTIVE"},
                {"$set": {"status": u["status"], "reversed_by": u["reversed_by"], "reversed_at": now}}, session=session)
            if r.matched_count != 1:
                raise StaleStateError(f"allocation {u['allocation_id']} changed concurrently")
        for iu in delta["invoice_updates"]:
            db.invoices.update_one({"tenant_id": tenant_id, "invoice_id": iu["invoice_id"]},
                                   {"$set": {"outstanding_amount_cents": iu["outstanding_amount_cents"], "status": iu["status"],
                                             "updated_at": now}, "$inc": {"version": 1}}, session=session)
        for cu in delta["collection_updates"]:
            r = db.collection_actions.update_one(
                {"tenant_id": tenant_id, "collection_action_id": cu["collection_action_id"], "status": "PENDING"},
                {"$set": {"status": cu["status"], "canceled_by_incident": incident_id, "canceled_at": now}}, session=session)
            if r.matched_count != 1:
                raise StaleStateError(f"collection action {cu['collection_action_id']} is no longer pending")
        for pu in delta.get("payment_updates", []):
            db.payments.update_one({"tenant_id": tenant_id, "payment_id": pu["payment_id"]},
                                   {"$set": {"refunded_cents": pu["refunded_cents"], "refund_status": "REQUESTED_SYNTHETIC_NO_MONEY_MOVED"}},
                                   session=session)
        fc_doc = None
        if delta.get("forecast"):
            fc_doc = write_forecast(tenant_id, delta["forecast"], "rewind-recovery-agent", session=session,
                                    incident_id=incident_id, basis_note="recalculated from corrected invoice balances")
        new_version = bump_state_version(tenant_id, session=session, expected=version)

        # dependency edges for the repair (graph shows green repaired path)
        add_dependency(tenant_id, incident_id, "incident", plan["plan_id"], "recovery", "INCIDENT_RESOLVED_BY", session, incident_id)
        for je in delta["new_journal_entries"]:
            add_dependency(tenant_id, plan["plan_id"], "recovery", je["journal_entry_id"], "journal_entry", "RECOVERY_POSTED_ENTRY", session, incident_id)
        for a in delta["new_allocations"]:
            add_dependency(tenant_id, plan["plan_id"], "recovery", a["allocation_id"], "allocation", "RECOVERY_CREATED_ALLOCATION", session, incident_id)
            add_dependency(tenant_id, a["allocation_id"], "allocation", a["invoice_id"], "invoice", "ALLOCATION_AFFECTED_INVOICE", session, incident_id)
        for cu in delta["collection_updates"]:
            add_dependency(tenant_id, plan["plan_id"], "recovery", cu["collection_action_id"], "collection_action", "RECOVERY_CANCELED_ACTION", session, incident_id)
        if fc_doc:
            add_dependency(tenant_id, plan["plan_id"], "recovery", fc_doc["forecast_id"], "forecast", "RECOVERY_RECALCULATED_FORECAST", session, incident_id)

        execution = {
            "execution_key": f"{tenant_id}:{incident_id}:{plan['plan_hash']}",
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "plan_id": plan["plan_id"],
            "plan_hash": plan["plan_hash"],
            "approval_id": (approval or {}).get("approval_id"),
            "status": "COMMITTED",
            "transaction": "mongodb-multi-document",
            "state_version_before": version,
            "state_version_after": new_version,
            "journal_entries_added": [je["journal_entry_id"] for je in delta["new_journal_entries"]],
            "allocations_added": [a["allocation_id"] for a in delta["new_allocations"]],
            "allocations_reversed": [u["allocation_id"] for u in delta["allocation_updates"]],
            "collection_actions_canceled": [c["collection_action_id"] for c in delta["collection_updates"]],
            "forecast_id": fc_doc["forecast_id"] if fc_doc else None,
            "result_state_hash": result["result_state_hash"],
            "sandbox_hash_match": plan.get("result_state_hash") == result["result_state_hash"] if plan.get("result_state_hash") else None,
            "committed_at": iso(now),
        }
        db.recovery_executions.insert_one(dict(execution), session=session)
        db.memory_outbox.insert_one({
            "outbox_id": f"OBX-{uuid.uuid4().hex[:10]}", "tenant_id": tenant_id, "incident_id": incident_id,
            "kind": "VALIDATED_LESSON", "status": "PENDING", "retry_count": 0, "last_error": None,
            "payload": {"plan_id": plan["plan_id"], "execution_key": execution["execution_key"]},
            "created_at": now, "updated_at": now,
        }, session=session)
        events.emit(tenant_id, "Committed financial repair", incident_id=incident_id, stage="EXECUTING", type="commit",
                    level="success",
                    detail=(f"MongoDB transaction: {len(execution['journal_entries_added'])} compensating/application entries, "
                            f"{len(execution['allocations_reversed'])} allocation reversed, "
                            f"{len(execution['collection_actions_canceled'])} reminder canceled; state v{version}→v{new_version}"),
                    data={"execution_key": execution["execution_key"]}, session=session)
        return execution

    out = run_transaction(txn)
    out["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


# ---------------------------------------------------------------------------- read model
def ledger_view(tenant_id: str) -> dict:
    db = get_db()
    tenant = db.tenants.find_one({"tenant_id": tenant_id})
    if tenant is None:
        raise KeyError(tenant_id)
    cust = {c["customer_id"]: c["name"] for c in db.customers.find({"tenant_id": tenant_id})}
    allocs = [strip_id(a) for a in db.payment_allocations.find({"tenant_id": tenant_id}).sort("created_at", 1)]
    invoices = []
    for inv in db.invoices.find({"tenant_id": tenant_id}).sort("invoice_id", 1):
        d = strip_id(inv)
        d["customer_name"] = cust.get(d["customer_id"], d["customer_id"])
        due = sim._date(d["due_date"])
        d["days_past_due"] = max(0, (sim._date(as_of()) - due).days) if d["outstanding_amount_cents"] > 0 else 0
        invoices.append(d)
    payments = []
    for p in db.payments.find({"tenant_id": tenant_id}).sort("received_at", 1):
        d = strip_id(p)
        allocated = sum(a["amount_cents"] for a in allocs if a["payment_id"] == d["payment_id"]
                        and a.get("kind", "APPLICATION") == "APPLICATION" and a["status"] == "ACTIVE")
        d["allocated_cents"] = allocated
        d["unapplied_cents"] = d["amount_cents"] - d.get("refunded_cents", 0) - allocated
        d["status"] = "APPLIED" if d["unapplied_cents"] == 0 else ("UNAPPLIED" if allocated == 0 else "PARTIALLY_APPLIED")
        payments.append(d)
    journal = [strip_id(j) for j in db.journal_entries.find({"tenant_id": tenant_id}).sort([("created_at", 1), ("journal_entry_id", 1)])]
    balances = sim.account_balances(journal)
    cols = [strip_id(c) for c in db.collection_actions.find({"tenant_id": tenant_id}).sort("created_at", 1)]
    fcs = [strip_id(f) for f in db.cash_forecasts.find({"tenant_id": tenant_id}).sort("version", -1)]
    current = next((f for f in fcs if f["status"] == "CURRENT"), None)
    incidents = list(db.incidents.find({"tenant_id": tenant_id}))
    open_inc = [i for i in incidents if i["status"] not in TERMINAL_INCIDENT_STATUSES]
    # Still-misallocated cash: open incidents whose repair has not committed, deduplicated by payment
    # (several incidents can be raised for the same payment).
    misallocated_by_payment: dict[str, int] = {}
    for i in open_inc:
        if i.get("execution"):
            continue
        key = i.get("payment_id") or i.get("incident_id")
        misallocated_by_payment[key] = max(misallocated_by_payment.get(key, 0), int(i.get("misallocated_amount_cents", 0) or 0))
    interventions = db.approvals.count_documents({"tenant_id": tenant_id, "status": {"$in": ["APPROVED", "REJECTED", "CONSUMED"]}})
    clarifications = db.agent_actions.count_documents({"tenant_id": tenant_id, "action_type": "REQUEST_CLARIFICATION"})
    lessons = db.memory_records.count_documents({"tenant_id": tenant_id, "memory_type": "LESSON", "status": "ACTIVE"})
    return {
        "tenant_id": tenant_id,
        "state_version": int(tenant.get("state_version", 0)),
        "as_of": as_of(),
        "invoices": invoices,
        "payments": payments,
        "allocations": allocs,
        "journal_entries": journal,
        "collection_actions": cols,
        "forecast": current,
        "forecast_history": [f for f in fcs if f["status"] != "CURRENT"][:5],
        "summary": {
            "cash_received_cents": sim.root_balance(balances, sim.CASH),
            "outstanding_receivables_cents": sum(i["outstanding_amount_cents"] for i in invoices),
            "ar_ledger_cents": sim.root_balance(balances, sim.AR),
            "unapplied_cash_cents": sim.root_balance(balances, sim.UNAPPLIED),
            "misallocated_cents": sum(misallocated_by_payment.values()),
            "incidents_total": len(incidents),
            "incidents_open": len(open_inc),
            "human_interventions": interventions + clarifications,
            "lessons_learned": lessons,
            "journal_entry_count": len(journal),
        },
    }
