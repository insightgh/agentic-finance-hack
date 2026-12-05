"""HTTP API (see docs/API_CONTRACT.md).  Tenant scoping is enforced server-side on every query.

Demo auth limitation: there is no user authentication; the tenant is selected by parameter and
only the two synthetic tenants exist.  Policy administration requires the X-Admin-Token header.
"""
from __future__ import annotations

import asyncio
import json
from typing import Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import get_settings
from app.fixtures import scenarios
from app.fixtures.seed import ResetError, reset_tenant
from app.integrations import providers
from app.integrations.mongodb_adapter import get_db, strip_id, utcnow
from app.services import approvals, dependency_graph, events, ledger, memory_learning, recovery_orchestrator
from app.services import demo as demo_svc
from app.services.incident_detector import watcher

router = APIRouter(prefix="/api")
TenantId = Literal["acme", "borealis"]


def _tenant(tenant_id: str) -> str:
    if tenant_id not in scenarios.TENANTS:
        raise HTTPException(404, f"unknown tenant '{tenant_id}'")
    return tenant_id


class TenantBody(BaseModel):
    tenant_id: TenantId = "acme"


class ResetBody(BaseModel):
    tenant_id: Optional[TenantId] = None


class ApproveBody(BaseModel):
    tenant_id: TenantId
    approved_by: str = Field(default="director (demo)", max_length=120)
    feedback_type: Literal["ONE_TIME_APPROVAL", "FACTUAL_CORRECTION", "NOTIFICATION_PREFERENCE", "STANDING_POLICY_CHANGE"] = "ONE_TIME_APPROVAL"
    note: str = Field(default="", max_length=500)


class RejectBody(BaseModel):
    tenant_id: TenantId
    rejected_by: str = Field(default="director (demo)", max_length=120)
    reason: str = Field(default="", max_length=500)


class PolicyUpdateBody(BaseModel):
    autonomous_reallocation_limit_cents: int = Field(ge=0, le=100_000_000)
    reason: str = Field(min_length=3, max_length=300)
    updated_by: str = Field(max_length=120)


# --------------------------------------------------------------------------------- health
@router.get("/health")
def health():
    s = get_settings()
    return {"status": "ok", "app_env": s.app_env, "demo_mode": s.demo_mode, "providers": providers.providers_health(),
            "change_stream": {"active": watcher.active, "detail": watcher.detail}}


@router.get("/market-context")
def market_context_view():
    """Currently pinned market context (SOFR cost of capital + Fed holiday calendar) and its provenance."""
    from app.services import market_context

    return {**market_context.view(), "provider": providers.market_data().health_check()}


@router.post("/market-context/refresh")
def market_context_refresh(x_admin_token: str = Header(default="")):
    """Forces a live provider fetch + insert, so it is an admin operation like policy administration."""
    from app.services import market_context

    if x_admin_token != get_settings().admin_token:
        raise HTTPException(403, "market-context refresh requires a valid X-Admin-Token")

    market_context.refresh(force=True)
    return market_context.view()


@router.get("/tenants")
def tenants():
    db = get_db()
    out = []
    for tid, t in scenarios.TENANTS.items():
        doc = db.tenants.find_one({"tenant_id": tid}) or {}
        pol = db.policies.find_one({"tenant_id": tid, "status": "ACTIVE"})
        out.append({"tenant_id": tid, "name": t["name"], "profile": t["profile"], "state_version": doc.get("state_version", 0),
                    "seeded": bool(doc), "policy": strip_id(pol) if pol else None})
    return out


@router.get("/ledger")
def ledger_view(tenant_id: str = Query("acme")):
    try:
        return ledger.ledger_view(_tenant(tenant_id))
    except KeyError:
        raise HTTPException(409, "tenant not seeded — POST /api/demo/reset")


@router.get("/dependencies")
def dependencies(tenant_id: str = Query("acme"), incident_id: Optional[str] = None):
    return dependency_graph.graph_view(_tenant(tenant_id), incident_id)


def _incident_detail(tenant_id: str, inc: dict) -> dict:
    db = get_db()
    inc = strip_id(inc)
    plans = [strip_id(p) for p in db.recovery_plans.find({"tenant_id": tenant_id, "incident_id": inc["incident_id"]}).sort("label", 1)]
    for p in plans:
        p.pop("snapshot_context", None)
    ev = [strip_id(e) for e in db.evidence.find({"tenant_id": tenant_id, "evidence_id": {"$in": inc.get("evidence_ids", [])}})]
    appr = db.approvals.find_one({"tenant_id": tenant_id, "incident_id": inc["incident_id"]}, sort=[("created_at", -1)])
    return {"incident": {k: v for k, v in inc.items() if k not in ("investigation", "blast_radius", "policy", "execution", "memory_update", "error_trace")},
            "evidence": ev, "investigation": inc.get("investigation"), "blast_radius": inc.get("blast_radius"), "plans": plans,
            "policy": inc.get("policy"), "approval": approvals.view(appr), "execution": inc.get("execution"),
            "memory_update": inc.get("memory_update")}


@router.get("/incidents")
def incidents(tenant_id: str = Query("acme")):
    db = get_db()
    out = []
    for i in db.incidents.find({"tenant_id": _tenant(tenant_id)}).sort("created_at", -1):
        d = strip_id(i)
        for k in ("investigation", "blast_radius", "policy", "execution", "memory_update", "error_trace"):
            d.pop(k, None)
        out.append(d)
    return out


@router.get("/incidents/{incident_id}")
def incident(incident_id: str, tenant_id: str = Query("acme")):
    inc = get_db().incidents.find_one({"tenant_id": _tenant(tenant_id), "incident_id": incident_id})
    if inc is None:
        raise HTTPException(404, "incident not found for this tenant")
    return _incident_detail(tenant_id, inc)


# --------------------------------------------------------------------------------- demo
@router.post("/demo/reset")
def demo_reset(body: ResetBody):
    if not get_settings().demo_mode:
        raise HTTPException(403, "demo reset is disabled (DEMO_MODE is false)")
    tids = [body.tenant_id] if body.tenant_id else list(scenarios.TENANTS)
    results = []
    for t in tids:
        try:
            results.append(reset_tenant(t))
        except ResetError as e:
            raise HTTPException(400, str(e))
    return {"ok": True, "tenants": tids, "results": results}


@router.post("/demo/create-incident")
def demo_create_incident(body: TenantBody):
    try:
        return demo_svc.create_incident(_tenant(body.tenant_id))
    except demo_svc.DemoError as e:
        raise HTTPException(409, str(e))


@router.post("/demo/submit-evidence")
def demo_submit_evidence(body: TenantBody):
    try:
        return demo_svc.submit_evidence(_tenant(body.tenant_id))
    except demo_svc.DemoError as e:
        raise HTTPException(409, str(e))


@router.post("/demo/run-learning-test")
def demo_learning(body: TenantBody):
    try:
        return demo_svc.run_learning_test(_tenant(body.tenant_id))
    except demo_svc.DemoError as e:
        raise HTTPException(409, str(e))


# --------------------------------------------------------------------------------- approvals
@router.post("/approvals/{approval_id}/approve")
def approve(approval_id: str, body: ApproveBody):
    tenant_id = _tenant(body.tenant_id)
    if body.feedback_type == "STANDING_POLICY_CHANGE":
        raise HTTPException(403, "Standing financial authority can only be changed through policy administration "
                                 "(POST /api/policies/{tenant_id} with an admin token). This approval stays one-time.")
    db = get_db()
    try:
        a = approvals.get(tenant_id, approval_id)
    except approvals.ApprovalError as e:
        raise HTTPException(e.code, str(e))
    if a["status"] != "PENDING":
        raise HTTPException(409, f"approval is {a['status']}")
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": a["incident_id"]})
    plan = db.recovery_plans.find_one({"tenant_id": tenant_id, "plan_id": a["plan_id"]})
    exp = a["expires_at"]
    if exp.tzinfo is None:
        from datetime import timezone

        exp = exp.replace(tzinfo=timezone.utc)
    if exp < utcnow():
        _expire_approval(tenant_id, a)
        raise HTTPException(410, "approval expired")
    if inc["status"] != "AWAITING_APPROVAL" or plan["plan_hash"] != a["plan_hash"]:
        raise HTTPException(409, "incident/plan no longer matches this approval")
    r = db.approvals.update_one({"_id": a["_id"], "status": "PENDING"},
                                {"$set": {"status": "APPROVED", "decided_by": body.approved_by, "decided_at": utcnow(),
                                          "feedback_type": body.feedback_type, "note": body.note}})
    if r.matched_count != 1:
        cur = db.approvals.find_one({"_id": a["_id"]}) or {}
        raise HTTPException(409, f"approval is {cur.get('status')} (changed concurrently)")
    events.emit(tenant_id, f"Human approved plan {plan['label']} (one-time, scoped)", incident_id=inc["incident_id"],
                stage="AWAITING_APPROVAL", agent="human", type="approval_granted", level="success",
                detail=f"{body.approved_by} · plan hash {a['plan_hash'][:12]}… · amount ${a['amount_cents'] / 100:,.0f} · "
                       f"state v{a['state_version']} · feedback: {body.feedback_type}. Does not change standing policy.")
    fb = memory_learning.record_human_feedback(tenant_id, body.feedback_type, body.note,
                                               {**a, "decided_by": body.approved_by})
    try:
        result = recovery_orchestrator.resume_after_approval(tenant_id, inc["incident_id"], approval_id)
    except recovery_orchestrator.TransitionError as e:
        raise HTTPException(409, f"incident is no longer awaiting approval: {e}")
    except approvals.ApprovalError as e:  # refused inside the commit transaction; incident moved to FAILED
        raise HTTPException(e.code, f"commit refused, no financial change made: {e}")
    except ledger.CommitRejected as e:
        raise HTTPException(409, f"commit refused, no financial change made: {e}")
    return {"approval": approvals.view(db.approvals.find_one({"_id": a["_id"]})), "incident": result, "feedback_memory": fb}


def _expire_approval(tenant_id: str, a: dict) -> None:
    """Mark a PENDING approval EXPIRED and move its incident out of AWAITING_APPROVAL (no financial change)."""
    db = get_db()
    r = db.approvals.update_one({"_id": a["_id"], "status": "PENDING"}, {"$set": {"status": "EXPIRED", "expired_at": utcnow()}})
    if r.matched_count != 1:
        return
    db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": a["plan_id"], "status": "AWAITING_APPROVAL"},
                                 {"$set": {"status": "APPROVAL_EXPIRED"}})
    try:
        recovery_orchestrator.transition(tenant_id, a["incident_id"], "REJECTED", error="approval expired")
    except recovery_orchestrator.TransitionError:
        return
    events.emit(tenant_id, "Approval expired — recovery not executed", incident_id=a["incident_id"], stage="REJECTED",
                agent="policy", type="approval_expired", level="warning",
                detail=f"{a['approval_id']} expired before it was approved; no financial change made")


@router.post("/approvals/{approval_id}/reject")
def reject(approval_id: str, body: RejectBody):
    tenant_id = _tenant(body.tenant_id)
    db = get_db()
    try:
        a = approvals.get(tenant_id, approval_id)
    except approvals.ApprovalError as e:
        raise HTTPException(e.code, str(e))
    if a["status"] != "PENDING":
        raise HTTPException(409, f"approval is {a['status']}")
    # Compare-and-set on PENDING so a reject can never overwrite an approval that is being executed.
    r = db.approvals.update_one({"_id": a["_id"], "status": "PENDING"},
                                {"$set": {"status": "REJECTED", "decided_by": body.rejected_by,
                                          "decided_at": utcnow(), "note": body.reason}})
    if r.matched_count != 1:
        cur = db.approvals.find_one({"_id": a["_id"]}) or {}
        raise HTTPException(409, f"approval is {cur.get('status')} (changed concurrently)")
    db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": a["plan_id"]}, {"$set": {"status": "REJECTED_BY_HUMAN"}})
    try:
        recovery_orchestrator.transition(tenant_id, a["incident_id"], "REJECTED",
                                         error=f"rejected by {body.rejected_by}: {body.reason}")
    except recovery_orchestrator.TransitionError as e:
        raise HTTPException(409, f"incident is no longer awaiting approval: {e}")
    events.emit(tenant_id, "Human rejected the proposed recovery", incident_id=a["incident_id"], stage="REJECTED", agent="human",
                type="approval_rejected", level="warning", detail=f"{body.rejected_by}: {body.reason or 'no reason given'} — no financial change made")
    return {"approval": approvals.view(db.approvals.find_one({"_id": a["_id"]})),
            "incident": strip_id(db.incidents.find_one({"tenant_id": tenant_id, "incident_id": a["incident_id"]}))}


@router.post("/policies/{tenant_id}")
def update_policy(tenant_id: str, body: PolicyUpdateBody, x_admin_token: str = Header(default="")):
    """Explicit policy administration — the only path that can change standing financial authority."""
    tenant_id = _tenant(tenant_id)
    if x_admin_token != get_settings().admin_token:
        raise HTTPException(403, "policy administration requires a valid X-Admin-Token")
    db = get_db()
    cur = db.policies.find_one({"tenant_id": tenant_id, "status": "ACTIVE"})
    new = {k: v for k, v in cur.items() if k != "_id"}
    new.update(policy_id=f"POL-{tenant_id}-v{cur['version'] + 1}", version=cur["version"] + 1,
               autonomous_reallocation_limit_cents=body.autonomous_reallocation_limit_cents,
               updated_at=utcnow(), updated_by=body.updated_by, change_reason=body.reason)
    db.policies.update_one({"_id": cur["_id"]}, {"$set": {"status": "SUPERSEDED"}})
    db.policies.insert_one(new)
    events.emit(tenant_id, "Policy administration changed autonomous limit", agent="human", type="policy_changed", level="warning",
                detail=f"{body.updated_by}: ${cur['autonomous_reallocation_limit_cents'] / 100:,.0f} → "
                       f"${body.autonomous_reallocation_limit_cents / 100:,.0f} ({body.reason})")
    return strip_id(new)


# --------------------------------------------------------------------------------- events / memory / metrics
@router.get("/events")
def list_events(tenant_id: str = Query("acme"), incident_id: Optional[str] = None, after_seq: int = 0):
    return events.list_events(_tenant(tenant_id), incident_id, after_seq)


@router.get("/events/stream")
async def stream_events(request: Request, tenant_id: str = Query("acme"), after_seq: int = 0):
    tenant_id = _tenant(tenant_id)

    async def gen():
        last = after_seq
        while not await request.is_disconnected():
            evs = await asyncio.to_thread(events.list_events, tenant_id, None, last)
            for e in evs:
                last = e["seq"]
                yield f"id: {e['seq']}\ndata: {json.dumps(e, default=str)}\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.get("/memory")
def memory(tenant_id: str = Query("acme")):
    return memory_learning.memory_view(_tenant(tenant_id))


@router.post("/memory/sync")
def memory_sync(body: TenantBody):
    return {"incidents": recovery_orchestrator.retry_memory_sync(_tenant(body.tenant_id))}


@router.get("/metrics")
def metrics(tenant_id: str = Query("acme")):
    try:
        return demo_svc.metrics(_tenant(tenant_id))
    except KeyError:
        raise HTTPException(409, "tenant not seeded")


@router.get("/learning")
def learning(tenant_id: str = Query("acme")):
    d = get_db().learning_runs.find_one({"tenant_id": _tenant(tenant_id)}, sort=[("created_at", -1)])
    return strip_id(d)
