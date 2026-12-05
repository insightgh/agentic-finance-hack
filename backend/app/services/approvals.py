"""Scoped, expiring, single-use human approvals.

An approval is bound to tenant + incident + plan hash + amount + state version + expiry.
It is consumed inside the same MongoDB transaction that commits the repair, so it can never
be reused for another plan or become standing authority.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from app.config import get_settings
from app.integrations.mongodb_adapter import get_db, iso, strip_id, utcnow


class ApprovalError(RuntimeError):
    def __init__(self, msg: str, code: int = 409):
        super().__init__(msg)
        self.code = code


def _usd(c: int) -> str:
    return f"${c / 100:,.0f}"


def create(tenant_id: str, incident: dict, plan: dict, policy: dict, evaluation: dict) -> dict:
    now = utcnow()
    amount = policy["amount_cents"]
    diff = evaluation.get("diff", {})
    outcome = []
    for inv in diff.get("invoices", []):
        outcome.append(f"{inv['invoice_id']}: {inv['before']['status']} → {inv['after']['status']} "
                       f"(outstanding {_usd(inv['before']['outstanding_amount_cents'])} → {_usd(inv['after']['outstanding_amount_cents'])})")
    for c in diff.get("collections", []):
        outcome.append(f"{c['collection_action_id']}: {c['before']} → {c['after']}")
    outcome.append(f"Actual cash {_usd(diff.get('cash_before_cents', 0))} → {_usd(diff.get('cash_after_cents', 0))}; "
                   f"payment allocated exactly once; original journal entries preserved")
    doc = {
        "approval_id": f"APR-{uuid.uuid4().hex[:10]}",
        "tenant_id": tenant_id,
        "incident_id": incident["incident_id"],
        "plan_id": plan["plan_id"],
        "plan_hash": plan["plan_hash"],
        "state_version": plan["base_state_version"],
        "amount_cents": amount,
        "required_role": policy.get("approver_role", "director"),
        "status": "PENDING",
        "scope": "ONE_TIME",
        "expires_at": now + timedelta(minutes=get_settings().approval_ttl_minutes),
        "created_at": now,
        "question": (f"Approve reallocation of {_usd(amount)} from {incident['wrong_invoice_id']} to "
                     f"{incident['correct_invoice_id']} based on verified remittance {incident['payment_id']}?"),
        "reasons": [r for r in policy["reasons"] if "exceeds" in r or "requires" in r or "approval" in r] or policy["reasons"],
        "strategy_name": plan["strategy_name"],
        "strategy_label": plan["label"],
        "evidence_ids": incident.get("evidence_ids", []),
        "expected_outcome": outcome,
        "decided_by": None,
        "decided_at": None,
        "feedback_type": None,
    }
    get_db().approvals.insert_one(dict(doc))
    return strip_id(doc)


def get(tenant_id: str, approval_id: str) -> dict:
    a = get_db().approvals.find_one({"tenant_id": tenant_id, "approval_id": approval_id})
    if a is None:
        raise ApprovalError("approval not found", 404)
    return a


def check_usable(a: dict, plan: dict, current_state_version: int) -> None:
    if a["status"] != "APPROVED":
        raise ApprovalError(f"approval is {a['status']}, not APPROVED")
    exp = a["expires_at"]
    if exp.tzinfo is None:
        from datetime import timezone

        exp = exp.replace(tzinfo=timezone.utc)
    if exp < utcnow():
        raise ApprovalError("approval expired", 410)
    if a["plan_hash"] != plan["plan_hash"] or a["plan_id"] != plan["plan_id"]:
        raise ApprovalError("approval is scoped to a different plan")
    if a["state_version"] != current_state_version:
        raise ApprovalError("financial state changed since approval was requested (stale)")


def consume_in_txn(session, tenant_id: str, approval_id: str, plan: dict, current_state_version: int) -> None:
    a = get_db().approvals.find_one({"tenant_id": tenant_id, "approval_id": approval_id}, session=session)
    if a is None:
        raise ApprovalError("approval not found", 404)
    check_usable(a, plan, current_state_version)
    r = get_db().approvals.update_one({"_id": a["_id"], "status": "APPROVED"},
                                      {"$set": {"status": "CONSUMED", "consumed_at": utcnow()}}, session=session)
    if r.matched_count != 1:
        raise ApprovalError("approval already consumed")


def view(a: dict | None) -> dict | None:
    if a is None:
        return None
    d = strip_id(a)
    for k in ("expires_at", "created_at", "decided_at", "consumed_at"):
        if k in d and d[k] is not None and not isinstance(d[k], str):
            d[k] = iso(d[k])
    return d
