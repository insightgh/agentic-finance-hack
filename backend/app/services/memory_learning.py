"""Memory registry (authoritative status in MongoDB) + validated self-improvement.

Cognee (or the LOCAL fallback) stores and retrieves contextual knowledge.  The MongoDB
`memory_records` registry is authoritative for status/provenance: a SUPERSEDED, INVALID or
UNVERIFIED memory can never authorise a financial action, regardless of what retrieval returns.
Learning never changes financial permissions; only policy administration can.
"""
from __future__ import annotations

import logging
import threading

from app.integrations import providers
from app.integrations.base import ProviderError
from app.integrations.mongodb_adapter import get_db, iso, strip_id, utcnow
from app.services import events
from app.services.ledger import add_dependency

log = logging.getLogger("rewind.memory")
_outbox_lock = threading.Lock()

AUTHORIZING_TYPES = {"LESSON"}


def can_authorize(rec: dict) -> bool:
    return rec.get("status") == "ACTIVE" and bool(rec.get("verified")) and rec.get("memory_type") in AUTHORIZING_TYPES


def upsert_record(tenant_id: str, mem: dict) -> dict:
    now = utcnow()
    doc = {
        "tenant_id": tenant_id,
        "memory_id": mem["memory_id"],
        "customer_id": mem.get("customer_id"),
        "memory_type": mem.get("memory_type", "NOTE"),
        "content": mem["content"],
        "status": mem.get("status", "UNVERIFIED"),
        "verified": bool(mem.get("verified", False)),
        "superseded_by": mem.get("superseded_by"),
        "scope": mem.get("scope", {}),
        "directive": mem.get("directive", {}),
        "source_evidence_ids": mem.get("source_evidence_ids", []),
        "incident_id": mem.get("incident_id"),
        "origin": mem.get("origin", ""),
        "provenance": mem.get("provenance", {}),
        "human_intervention_required": mem.get("human_intervention_required"),
        "cognee_dataset": None,
        "cognee_reference": None,
        "sync_status": "PENDING",
        "sync_provider": None,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    get_db().memory_records.update_one({"tenant_id": tenant_id, "memory_id": mem["memory_id"]},
                                       {"$setOnInsert": doc}, upsert=True)
    return strip_id(get_db().memory_records.find_one({"tenant_id": tenant_id, "memory_id": mem["memory_id"]}))


def sync_to_provider(tenant_id: str, memory_id: str) -> dict:
    rec = get_db().memory_records.find_one({"tenant_id": tenant_id, "memory_id": memory_id})
    p = providers.memory()
    try:
        ref = p.remember_verified(tenant_id, rec)
        get_db().memory_records.update_one({"_id": rec["_id"]}, {"$set": {
            "sync_status": "SYNCED", "sync_provider": p.name, "sync_mode": p.mode, "cognee_dataset": ref.get("dataset"),
            "cognee_reference": ref.get("reference"), "last_sync_error": None, "updated_at": utcnow()}})
        return {"ok": True, **ref}
    except Exception as e:  # noqa: BLE001
        get_db().memory_records.update_one({"_id": rec["_id"]}, {"$set": {
            "sync_status": "FAILED", "sync_provider": p.name, "last_sync_error": f"{type(e).__name__}: {str(e)[:300]}",
            "updated_at": utcnow()}})
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}", "provider": p.name, "mode": p.mode}


def seed_memory(tenant_id: str, mem: dict) -> dict:
    upsert_record(tenant_id, mem)
    return sync_to_provider(tenant_id, mem["memory_id"])


def recall_for_agent(tenant_id: str, customer_id: str | None, query: str, session_id: str | None = None,
                     agent: str = "accounting", incident_id: str | None = None) -> dict:
    """Retrieve memory via the provider, then join with the authoritative registry."""
    p = providers.memory()
    try:
        hits = p.recall_context(tenant_id, customer_id, query, session_id=session_id, top_k=8)
        error = None
    except Exception as e:  # noqa: BLE001
        hits, error = [], f"{type(e).__name__}: {str(e)[:200]}"
    reg = {r["memory_id"]: r for r in get_db().memory_records.find({"tenant_id": tenant_id})}
    out, seen = [], set()
    for h in hits:
        mid = h.get("memory_id")
        if not mid or mid in seen or mid not in reg:
            continue
        r = reg[mid]
        if r["tenant_id"] != tenant_id:
            continue
        seen.add(mid)
        out.append({
            "memory_id": mid, "content": r["content"], "memory_type": r["memory_type"], "status": r["status"],
            "verified": r.get("verified", False), "can_authorize": can_authorize(r), "directive": r.get("directive", {}),
            "superseded_by": r.get("superseded_by"), "score": h.get("score"), "provider": h.get("provider", p.name),
            "reference": h.get("reference"), "customer_id": r.get("customer_id"),
        })
    events.emit(tenant_id, f"Retrieved {len(out)} memories from {p.name}", incident_id=incident_id, agent=agent,
                type="memory_retrieved", level="warning" if error else "info",
                detail=(f"query: \"{query[:90]}\" · session {session_id or '-'} · "
                        + (", ".join(f"{m['memory_id']} [{m['status']}]" for m in out) or "no matching memories")
                        + (f" · ERROR {error}" if error else "")),
                data={"provider": p.name, "mode": p.mode, "memories": [{k: m[k] for k in ("memory_id", "status", "score")} for m in out],
                      "error": error})
    return {"provider": p.name, "mode": p.mode, "memories": out, "error": error, "session_id": session_id}


def lesson_memory_id(tenant_id: str, incident_id: str) -> str:
    return f"MEM-{tenant_id}-lesson-{incident_id.split('-')[-1]}"


def process_outbox(tenant_id: str, incident_id: str | None = None) -> list[dict]:
    """Deliver pending memory updates created transactionally by financial commits."""
    db = get_db()
    q = {"tenant_id": tenant_id, "status": {"$in": ["PENDING", "FAILED"]}}
    if incident_id:
        q["incident_id"] = incident_id
    results = []
    with _outbox_lock:
        for ob in list(db.memory_outbox.find(q)):
            results.append(_deliver(ob))
    return results


def _deliver(ob: dict) -> dict:
    db = get_db()
    tenant_id, incident_id = ob["tenant_id"], ob["incident_id"]
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
    p = providers.memory()
    lesson_id = lesson_memory_id(tenant_id, incident_id)
    try:
        lesson_rec = db.memory_records.find_one({"tenant_id": tenant_id, "memory_id": lesson_id})
        if lesson_rec is None:
            customer = db.customers.find_one({"tenant_id": tenant_id, "customer_id": inc["customer_id"]}) or {}
            roots = inc.get("root_memory_ids", [])
            root_text = "; ".join(r["content"] for r in db.memory_records.find({"tenant_id": tenant_id, "memory_id": {"$in": roots}}))
            plan = db.recovery_plans.find_one({"tenant_id": tenant_id, "plan_id": inc.get("selected_plan_id")}) or {}
            ctx = {"tenant_id": tenant_id, "customer_id": inc["customer_id"], "customer_name": customer.get("name", inc["customer_id"]),
                   "incident_id": incident_id, "evidence_ids": inc.get("evidence_ids", []), "invalidated_memory_ids": roots,
                   "invalidated_memory_text": root_text, "wrong_invoice_id": inc.get("wrong_invoice_id"),
                   "correct_invoice_id": inc.get("correct_invoice_id"), "payment_id": inc.get("payment_id"),
                   "plan_executed": plan.get("strategy_name")}
            draft, prov = providers.reason("draft_lesson", ctx)
            if inc["customer_id"] not in draft.customer_id and draft.customer_id != inc["customer_id"]:
                draft.customer_id = inc["customer_id"]
            execution = db.recovery_executions.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) or {}
            approval_used = bool(execution.get("approval_id"))
            lesson_rec = upsert_record(tenant_id, {
                "memory_id": lesson_id, "customer_id": inc["customer_id"], "memory_type": "LESSON",
                "content": draft.lesson, "status": "ACTIVE", "verified": True,
                "scope": {"customer_id": inc["customer_id"], "applies_to": draft.applies_to,
                          "tenant_id": tenant_id, "not_valid_for": "changing financial permissions or limits"},
                "directive": {"kind": "REQUIRE_VERIFIED_REMITTANCE", "lookup_source": "synthetic-bank-remittance-feed",
                              "fallback": "HOLD_UNAPPLIED_AND_REQUEST_CLARIFICATION"},
                "source_evidence_ids": inc.get("evidence_ids", []), "incident_id": incident_id,
                "origin": f"Validated lesson from committed recovery of {incident_id}",
                "human_intervention_required": approval_used,
                "provenance": {"incident_id": incident_id, "invalidated_memory_ids": roots,
                               "validation_outcome": "financial correction committed; all hard invariants passed",
                               "financial_correction_refs": {"execution_key": execution.get("execution_key"),
                                                             "journal_entries": execution.get("journal_entries_added", []),
                                                             "allocations": execution.get("allocations_added", [])},
                               "lesson_author": prov, "approval_id": execution.get("approval_id"),
                               "committed_at": execution.get("committed_at"), "learned_at": iso()},
            })
            add_dependency(tenant_id, incident_id, "incident", lesson_id, "lesson", "INCIDENT_PRODUCED_LESSON", incident_id=incident_id)
            for r in roots:
                add_dependency(tenant_id, lesson_id, "lesson", r, "memory", "LESSON_SUPERSEDES", incident_id=incident_id)
        # authoritative invalidation happens regardless of provider availability
        for r in inc.get("root_memory_ids", []):
            db.memory_records.update_one({"tenant_id": tenant_id, "memory_id": r, "status": {"$ne": "SUPERSEDED"}},
                                         {"$set": {"status": "SUPERSEDED", "superseded_by": lesson_id,
                                                   "superseded_at": utcnow(), "updated_at": utcnow()},
                                          "$inc": {"version": 1}})
        events.emit(tenant_id, "Superseded outdated heuristic in memory registry", incident_id=incident_id,
                    stage="MEMORY_UPDATING", agent="rewind", type="memory_superseded", level="info",
                    detail=f"{', '.join(inc.get('root_memory_ids', []))} → SUPERSEDED by {lesson_id}; it can no longer influence allocation decisions")

        # provider sync (may fail → MEMORY_SYNC_PENDING, never silently reported as success)
        ref = p.remember_verified(tenant_id, lesson_rec)
        db.memory_records.update_one({"tenant_id": tenant_id, "memory_id": lesson_id}, {"$set": {
            "sync_status": "SYNCED", "sync_provider": p.name, "sync_mode": p.mode, "cognee_dataset": ref.get("dataset"),
            "cognee_reference": ref.get("reference"), "last_sync_error": None, "updated_at": utcnow()}})
        supersede_errors = []
        for r in inc.get("root_memory_ids", []):
            try:
                p.supersede_memory(tenant_id, r, {"memory_id": lesson_id})
            except Exception as e:  # noqa: BLE001 - registry is authoritative; record the provider failure
                log.warning("provider supersede failed: %s", e)
                supersede_errors.append(f"{r}: {type(e).__name__}: {str(e)[:200]}")
        improve = p.improve_memory(tenant_id, None)
        now = utcnow()
        # The lesson is stored and the registry (authoritative) has superseded the heuristic, but if the provider
        # could not mark it superseded we must not claim a clean SYNCED state.
        provider_supersede = ({"status": "FAILED", "errors": supersede_errors} if supersede_errors
                              else {"status": "DONE", "errors": []})
        memory_update = {"status": "SYNCED_PARTIAL" if supersede_errors else "SYNCED",
                         "provider_supersede": provider_supersede, "provider": p.name, "mode": p.mode, "lesson_memory_id": lesson_id,
                         "lesson": lesson_rec["content"], "superseded_memory_ids": inc.get("root_memory_ids", []),
                         "improve_called": bool(improve.get("called")), "improve_status": improve.get("status"),
                         "improve_detail": improve.get("detail"), "dataset": ref.get("dataset"),
                         "reference": ref.get("reference"), "attempts": ob.get("retry_count", 0) + 1,
                         "last_error": ("provider supersede failed (registry already SUPERSEDED): " + "; ".join(supersede_errors))
                         if supersede_errors else None}
        db.memory_outbox.update_one({"_id": ob["_id"]}, {"$set": {"status": "DONE", "updated_at": now, "last_error": memory_update["last_error"]},
                                                         "$inc": {"retry_count": 1}})
        db.incidents.update_one({"tenant_id": tenant_id, "incident_id": incident_id}, {"$set": {"memory_update": memory_update}})
        events.emit(tenant_id, f"Updated {p.name} memory with validated lesson"
                    + (" (provider supersede failed)" if supersede_errors else ""), incident_id=incident_id,
                    stage="MEMORY_UPDATING", agent="rewind", type="memory_updated",
                    level="warning" if supersede_errors else "success",
                    detail=(f"{lesson_id} remembered in {ref.get('dataset')} ({p.mode}); improve(): "
                            f"{improve.get('status')} — {str(improve.get('detail', ''))[:120]}"),
                    data=memory_update)
        return {"outbox_id": ob["outbox_id"], "status": "DONE", "memory_update": memory_update}
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:300]}"
        db.memory_outbox.update_one({"_id": ob["_id"]}, {"$set": {"status": "FAILED", "last_error": err, "updated_at": utcnow()},
                                                         "$inc": {"retry_count": 1}})
        db.memory_records.update_one({"tenant_id": tenant_id, "memory_id": lesson_id},
                                     {"$set": {"sync_status": "FAILED", "last_sync_error": err}})
        memory_update = {"status": "PENDING", "provider": p.name, "mode": p.mode, "lesson_memory_id": lesson_id,
                         "superseded_memory_ids": (inc or {}).get("root_memory_ids", []), "improve_called": False,
                         "attempts": ob.get("retry_count", 0) + 1, "last_error": err}
        db.incidents.update_one({"tenant_id": tenant_id, "incident_id": incident_id}, {"$set": {"memory_update": memory_update}})
        events.emit(tenant_id, "Memory sync pending — provider call failed", incident_id=incident_id,
                    stage="MEMORY_SYNC_PENDING", agent="rewind", type="memory_sync_failed", level="error",
                    detail=f"Financial correction is committed; memory update queued for retry. {err}")
        return {"outbox_id": ob["outbox_id"], "status": "FAILED", "error": err, "memory_update": memory_update}


def memory_view(tenant_id: str) -> dict:
    db = get_db()
    p = providers.memory()
    recs = [strip_id(r) for r in db.memory_records.find({"tenant_id": tenant_id}).sort("created_at", 1)]
    for r in recs:
        r["can_authorize"] = can_authorize(r)
    outbox = [strip_id(o) for o in db.memory_outbox.find({"tenant_id": tenant_id}).sort("created_at", -1)]
    latest = db.learning_runs.find_one({"tenant_id": tenant_id}, sort=[("created_at", -1)])
    return {"provider": {"name": p.name, "mode": p.mode, "dataset": f"rewind_{tenant_id}"}, "records": recs,
            "outbox": outbox, "latest_learning_test": strip_id(latest)}


def record_human_feedback(tenant_id: str, feedback_type: str, note: str, approval: dict) -> dict | None:
    """Human feedback is typed.  Preferences/corrections become advisory memories; they never grant authority."""
    if feedback_type not in ("NOTIFICATION_PREFERENCE", "FACTUAL_CORRECTION") or not note:
        return None
    mid = f"MEM-{tenant_id}-{'pref' if feedback_type == 'NOTIFICATION_PREFERENCE' else 'fact'}-{approval['approval_id'][-6:]}"
    mem = {
        "memory_id": mid, "customer_id": None, "memory_type": "PREFERENCE" if feedback_type == "NOTIFICATION_PREFERENCE" else "FACT_CORRECTION",
        "content": note, "status": "ACTIVE" if feedback_type == "NOTIFICATION_PREFERENCE" else "UNVERIFIED",
        "verified": feedback_type == "NOTIFICATION_PREFERENCE",
        "scope": {"applies_to": "advisory only — cannot change financial permissions"},
        "directive": {"kind": feedback_type}, "incident_id": approval["incident_id"],
        "origin": f"Human feedback on {approval['approval_id']} by {approval.get('decided_by')}",
    }
    return seed_memory(tenant_id, mem)
