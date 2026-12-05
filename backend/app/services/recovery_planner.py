"""Turns reasoning-model proposals into canonical, hash-bound candidate recovery plans.

The model proposes; this module normalises operations to the allowlist, drops malformed
proposals, guarantees the minimum comparison set (naive / compensating / cash-movement)
using deterministic templates when the model omitted one, and binds each plan to the
base snapshot via SHA-256.
"""
from __future__ import annotations

from app.integrations import providers
from app.integrations.deterministic_reasoner import DeterministicReasoner
from app.models.reasoning import RecoveryPlanProposal
from app.sim import rewind_sim as sim

OP_FIELDS = {
    "REVERSE_ALLOCATION": ("allocation_id",),
    "APPLY_PAYMENT": ("payment_id", "invoice_id", "amount_cents"),
    "CANCEL_PENDING_REMINDER": ("collection_action_id",),
    "RECALCULATE_FORECAST": (),
    "REQUEST_CLARIFICATION": ("reason",),
    "REQUEST_APPROVAL": ("reason",),
    "PROPOSE_REFUND": ("payment_id", "amount_cents"),
}
CLASS_ORDER = {"naive": 0, "compensating": 1, "cash": 2, "other": 3}
_template = DeterministicReasoner(reason="template")


def normalise_ops(raw_ops: list[dict]) -> tuple[list[dict], list[str]]:
    ops, problems = [], []
    for i, o in enumerate(raw_ops):
        t = o.get("type")
        if t not in OP_FIELDS:
            problems.append(f"op {i}: type {t!r} not allowlisted")
            continue
        clean = {"type": t}
        for f in OP_FIELDS[t]:
            v = o.get(f)
            if f == "amount_cents":
                if isinstance(v, str) and v.strip().isdigit():
                    v = int(v.strip())
                if not isinstance(v, int) or isinstance(v, bool):
                    problems.append(f"op {i}: amount_cents must be integer cents")
                    v = None
            if v is None and f != "reason":
                problems.append(f"op {i}: missing {f}")
            if v is not None:
                clean[f] = v
        if t in ("REQUEST_CLARIFICATION", "REQUEST_APPROVAL"):
            clean["reason"] = str(o.get("reason") or "")[:200]
        ops.append(clean)
    return ops, problems


def classify(ops: list[dict], verified_invoice_id: str) -> str:
    types = [o["type"] for o in ops]
    if "PROPOSE_REFUND" in types:
        return "cash"
    if "REVERSE_ALLOCATION" in types and any(o["type"] == "APPLY_PAYMENT" and o.get("invoice_id") == verified_invoice_id for o in ops):
        return "compensating"
    if "APPLY_PAYMENT" in types and "REVERSE_ALLOCATION" not in types:
        return "naive"
    return "other"


def generate_candidates(ctx: dict) -> tuple[list[dict], dict]:
    """Return (candidate plan dicts without hashes, provenance)."""
    proposals, prov = providers.reason("propose_plans", ctx)
    source = "gemini" if prov["provider"] == "gemini" and not prov.get("fallback") else "template"
    cands = []
    seen_sigs = set()
    for p in proposals.plans[:6]:
        ops, problems = normalise_ops([o.to_op() for o in p.operations])
        sig = sim.canonical_json(ops)
        if not ops or sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        cands.append({"proposal": p, "operations": ops, "problems": problems, "source": source,
                      "class": classify(ops, ctx["verified_invoice_id"])})
    have = {c["class"] for c in cands}
    if source == "gemini":
        for t in _template.propose_plans(ctx).plans:
            ops, problems = normalise_ops([o.to_op() for o in t.operations])
            cls = classify(ops, ctx["verified_invoice_id"])
            if cls not in have and sim.canonical_json(ops) not in seen_sigs:
                cands.append({"proposal": t, "operations": ops, "problems": problems, "source": "template", "class": cls})
                have.add(cls)
    cands.sort(key=lambda c: (CLASS_ORDER[c["class"]], c["source"] != "gemini"))
    return cands, prov


def finalise(cands: list[dict], *, tenant_id: str, incident_id: str, base_hash: str, base_state_version: int,
             snapshot_context: dict) -> list[dict]:
    plans = []
    for i, c in enumerate(cands):
        label = chr(ord("A") + i)
        p: RecoveryPlanProposal = c["proposal"]
        ph = sim.plan_hash(tenant_id, incident_id, base_hash, c["operations"])
        plans.append({
            "plan_id": f"PLAN-{incident_id.split('-', 1)[-1]}-{label}",
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "label": label,
            "strategy_name": p.strategy_name,
            "strategy_class": c["class"],
            "source": c["source"],
            "rationale": p.rationale,
            "operations": c["operations"],
            "normalisation_problems": c["problems"],
            "plan_hash": ph,
            "base_snapshot_hash": base_hash,
            "base_state_version": base_state_version,
            "snapshot_context": snapshot_context,
            "model_estimated_cost_cents": p.estimated_operational_cost_cents,
            "uncertainties": p.uncertainties,
            "supporting_evidence_ids": p.supporting_evidence_ids,
            "suspected_memory_ids": p.suspected_memory_ids,
            "status": "CANDIDATE",
        })
    return plans
