"""Autonomous contradiction detection.

A deterministic comparison (not a model) detects that verified remittance evidence names a
different invoice than the payment's current active allocation.  Detection is triggered by a
MongoDB change stream on `evidence` inserts when available (replica set / Atlas), with a
direct-call fallback.  Incident creation is idempotent via a unique (tenant_id, detection_key).
"""
from __future__ import annotations

import logging
import threading
import time

from pymongo.errors import DuplicateKeyError, PyMongoError

from app.config import get_settings
from app.integrations.mongodb_adapter import get_db, next_seq, strip_id, utcnow
from app.services import events
from app.services.ledger import add_dependency, get_state_version

log = logging.getLogger("rewind.detector")


def evidence_mismatch(content: dict, payment: dict, allocation: dict) -> list[str]:
    """Deterministic consistency check of remittance content against the payment it names.

    The remittance must state the amount being reallocated (the contradicted allocation's amount or the full payment
    amount), the payment's customer and its currency.  Anything else is not enough to act on
    autonomously: the incident is opened as INSUFFICIENT_EVIDENCE."""
    problems = []
    amt = content.get("amount_cents")
    if not isinstance(amt, int) or isinstance(amt, bool):
        problems.append(f"remittance amount {amt!r} is not integer cents")
    elif amt != allocation.get("amount_cents") and amt != payment.get("amount_cents"):
        problems.append(f"remittance amount {amt} != allocation amount {allocation.get('amount_cents')} "
                        f"/ payment amount {payment.get('amount_cents')}")
    if content.get("customer_id") != payment.get("customer_id"):
        problems.append(f"remittance customer {content.get('customer_id')!r} != payment customer {payment.get('customer_id')!r}")
    if content.get("currency") != payment.get("currency"):
        problems.append(f"remittance currency {content.get('currency')!r} != payment currency {payment.get('currency')!r}")
    return problems


def detect(tenant_id: str, evidence: dict) -> tuple[dict | None, bool]:
    """Return (incident, created_now).  None when the evidence contradicts nothing."""
    if evidence.get("source_type") != "BANK_REMITTANCE":
        return None, False
    db = get_db()
    content = evidence.get("content", {})
    pid, vinv = content.get("payment_id"), content.get("invoice_id")
    active = list(db.payment_allocations.find({"tenant_id": tenant_id, "payment_id": pid, "kind": "APPLICATION", "status": "ACTIVE"}))
    if not active:
        return None, False
    wrong = [a for a in active if a["invoice_id"] != vinv]
    if not wrong:
        events.emit(tenant_id, f"Remittance {evidence['evidence_id']} confirms current allocation of {pid}", agent="rewind",
                    type="evidence_consistent", level="success", detail=f"{pid} → {vinv}")
        return None, False
    a = wrong[0]
    detection_key = f"{evidence['evidence_id']}:{pid}"
    existing = db.incidents.find_one({"tenant_id": tenant_id, "detection_key": detection_key})
    if existing:
        return strip_id(existing), False
    action = db.agent_actions.find_one({"tenant_id": tenant_id, "output_entity_ids": a["allocation_id"]}) or {}
    payment = db.payments.find_one({"tenant_id": tenant_id, "payment_id": pid}) or {}
    seq = next_seq(f"incident:{tenant_id}")
    incident_id = f"INC-{tenant_id}-{seq:04d}"
    mismatch = evidence_mismatch(content, payment, a)
    status = "DETECTED" if evidence.get("verified") and not mismatch else "INSUFFICIENT_EVIDENCE"
    ev_amt = content.get("amount_cents")
    now = utcnow()
    doc = {
        "incident_id": incident_id, "tenant_id": tenant_id, "incident_type": "PAYMENT_MISALLOCATION",
        "status": status, "detection_key": detection_key, "customer_id": payment.get("customer_id"),
        "payment_id": pid, "wrong_invoice_id": a["invoice_id"], "correct_invoice_id": vinv,
        "wrong_allocation_id": a["allocation_id"], "original_action_id": action.get("action_id"),
        "root_memory_ids": [], "evidence_ids": [evidence["evidence_id"]], "affected_entity_ids": [],
        "misallocated_amount_cents": a["amount_cents"], "selected_plan_id": None,
        "verified_amount_cents": ev_amt if not mismatch and isinstance(ev_amt, int) and not isinstance(ev_amt, bool) else None,
        "evidence_mismatch": mismatch or None,
        "base_state_version": get_state_version(tenant_id), "policy_decision": None, "approval_id": None,
        "contradiction": {"field": "invoice_id", "current_value": a["invoice_id"], "verified_value": vinv,
                          "payment_id": pid, "allocation_id": a["allocation_id"]},
        "stage_history": [{"status": status, "at": now}], "created_at": now, "resolved_at": None,
        "detected_via": None,
    }
    try:
        db.incidents.insert_one(dict(doc))
    except DuplicateKeyError:
        return strip_id(db.incidents.find_one({"tenant_id": tenant_id, "detection_key": detection_key})), False
    add_dependency(tenant_id, evidence["evidence_id"], "evidence", incident_id, "incident", "EVIDENCE_TRIGGERED_INCIDENT",
                   incident_id=incident_id)
    events.emit(tenant_id, "Contradictory remittance detected", incident_id=incident_id, stage=status, agent="rewind",
                type="contradiction_detected", level="error" if status == "DETECTED" else "warning",
                detail=(f"Verified remittance {evidence['evidence_id']} says {pid} → {vinv}; active allocation "
                        f"{a['allocation_id']} points to {a['invoice_id']} (deterministic invoice_id comparison)"
                        + ("" if evidence.get("verified") else " — evidence NOT verified; awaiting clarification")
                        + (f" — evidence inconsistent with payment ({'; '.join(mismatch)}); awaiting clarification" if mismatch else "")),
                data={"evidence_id": evidence["evidence_id"], "allocation_id": a["allocation_id"]})
    return strip_id(doc), True


def handle_new_evidence(tenant_id: str, evidence: dict, via: str) -> dict | None:
    inc, created = detect(tenant_id, evidence)
    if inc and created:
        get_db().incidents.update_one({"tenant_id": tenant_id, "incident_id": inc["incident_id"]}, {"$set": {"detected_via": via}})
        if inc["status"] == "DETECTED":
            from app.services.recovery_orchestrator import start_recovery_async

            start_recovery_async(tenant_id, inc["incident_id"])
    return inc


class EvidenceWatcher:
    """MongoDB change stream on evidence inserts → autonomous detection."""

    def __init__(self):
        self.active = False
        self.detail = "not started"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if not get_settings().enable_change_streams:
            self.detail = "disabled by ENABLE_CHANGE_STREAMS=false"
            return
        self._thread = threading.Thread(target=self._run, name="evidence-change-stream", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        resume_token = None
        while not self._stop.is_set():
            try:
                pipeline = [{"$match": {"operationType": "insert"}}]
                with get_db().evidence.watch(pipeline, resume_after=resume_token, max_await_time_ms=1000) as stream:
                    self.active = True
                    self.detail = "watching evidence inserts (MongoDB change stream)"
                    while not self._stop.is_set() and stream.alive:
                        change = stream.try_next()
                        if change is None:
                            continue
                        resume_token = stream.resume_token
                        doc = change.get("fullDocument") or {}
                        try:
                            handle_new_evidence(doc["tenant_id"], strip_id(doc), via="change_stream")
                        except Exception:  # noqa: BLE001
                            log.exception("detector failed for evidence %s", doc.get("evidence_id"))
            except PyMongoError as e:
                self.active = False
                self.detail = f"change stream unavailable: {type(e).__name__}: {str(e)[:120]}"
                log.warning(self.detail)
                time.sleep(2)
        self.active = False


watcher = EvidenceWatcher()
