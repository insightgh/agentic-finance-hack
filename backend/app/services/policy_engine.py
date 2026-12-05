"""Deterministic, tenant-specific human-intervention policy.

Authoritative limits come only from the `policies` collection (trusted records).  Preferences
retrieved from memory are advisory: they can be displayed, but can never loosen a decision.
"""
from __future__ import annotations

from app.integrations.mongodb_adapter import get_db, strip_id

AUTO_EXECUTE = "AUTO_EXECUTE"
REQUEST_CLARIFICATION = "REQUEST_CLARIFICATION"
REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
DENY = "DENY"


def active_policy(tenant_id: str, session=None) -> dict:
    p = get_db().policies.find_one({"tenant_id": tenant_id, "status": "ACTIVE"}, session=session)
    if p is None:
        raise KeyError(f"no active policy for tenant {tenant_id}")
    return strip_id(p)


def _usd(c: int) -> str:
    return f"${c / 100:,.0f}"


def reallocation_amount(ops: list[dict], sim_result: dict | None = None) -> int:
    """Financial amount being moved between invoices (counted once, not per operation)."""
    rev = sum(o.get("amount_cents") or 0 for o in ops if o["type"] == "APPLY_PAYMENT")
    if sim_result:
        rev_from_sim = sum(j["debit_lines"][0]["amount_cents"] for j in sim_result.get("delta", {}).get("new_journal_entries", [])
                           if j["entry_type"] == "APPLICATION_REVERSAL")
        return max(rev, rev_from_sim)
    return rev


def evaluate(tenant_id: str, ops: list[dict], *, verdict: str, evidence_verified: bool,
             sim_result: dict | None = None, preferences: list[dict] | None = None, session=None) -> dict:
    pol = active_policy(tenant_id, session=session)
    reasons: list[str] = []
    decision = AUTO_EXECUTE
    amount = reallocation_amount(ops, sim_result)
    types = {o["type"] for o in ops}
    ext_cash = (sim_result or {}).get("diff", {}).get("external_cash_movement_cents", 0) or 0

    def escalate(new: str, why: str):
        nonlocal decision
        order = [AUTO_EXECUTE, REQUEST_CLARIFICATION, REQUIRE_APPROVAL, DENY]
        reasons.append(why)
        if order.index(new) > order.index(decision):
            decision = new

    if verdict == "FAIL":
        escalate(DENY, "Plan violates hard accounting invariants; ineligible regardless of value")
    if not evidence_verified:
        if pol.get("ambiguous_evidence_requires_approval", True):
            escalate(REQUEST_CLARIFICATION, "Corrective evidence is not verified by a trusted issuer; clarification required")
    if "PROPOSE_REFUND" in types or ext_cash:
        # Hard rule, independent of policy flags: external cash movement is never auto-executed.
        escalate(REQUIRE_APPROVAL, f"External cash movement ({_usd(ext_cash)} refund) always requires {pol.get('approver_role', 'human')} approval")
    if verdict == "REVIEW":
        approval_flags = ", ".join((sim_result or {}).get("approval_requirements") or []) or "unspecified"
        escalate(REQUIRE_APPROVAL, f"Simulator verdict is REVIEW ({approval_flags}); human approval required")
    if amount > pol["autonomous_reallocation_limit_cents"]:
        escalate(REQUIRE_APPROVAL,
                 f"Correction {_usd(amount)} exceeds {tenant_id}'s autonomous reallocation limit "
                 f"{_usd(pol['autonomous_reallocation_limit_cents'])}; {pol.get('approver_role', 'director')} approval required")
    elif amount:
        reasons.append(f"Non-cash reallocation {_usd(amount)} is within the autonomous limit "
                       f"{_usd(pol['autonomous_reallocation_limit_cents'])} with verified evidence")
    if "CANCEL_PENDING_REMINDER" in types and not pol.get("can_cancel_pending_reminders", False):
        escalate(REQUIRE_APPROVAL, "Tenant policy does not allow autonomous cancellation of pending reminders")
    if "REQUEST_APPROVAL" in types:
        escalate(REQUIRE_APPROVAL, "Plan explicitly requests human approval")
    if "REQUEST_CLARIFICATION" in types:
        escalate(REQUEST_CLARIFICATION, "Plan requests clarification")
    advisory = [{"memory_id": p.get("memory_id"), "content": p.get("content"), "advisory_only": True}
                for p in (preferences or [])]
    return {"decision": decision, "reasons": reasons, "amount_cents": amount, "tenant_policy": pol,
            "approver_role": pol.get("approver_role", "controller"), "preferences_retrieved": advisory}
