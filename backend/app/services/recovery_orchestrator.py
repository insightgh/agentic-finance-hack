"""Rewind recovery agent: an explicit state machine, run autonomously after detection.

DETECTED → INVESTIGATING → IMPACT_TRACED → PLANNING → SIMULATING → VALIDATING
        → EXECUTING | AWAITING_APPROVAL → MEMORY_UPDATING → RECOVERED
Failure states: FAILED, STALE_STATE, INSUFFICIENT_EVIDENCE, REJECTED, MEMORY_SYNC_PENDING
"""
from __future__ import annotations

import logging
import threading
import time
import traceback

from app.config import get_settings
from app.integrations import providers
from app.integrations.mongodb_adapter import get_db, iso, strip_id, utcnow
from app.sim import rewind_sim as sim
from app.services import approvals, dependency_graph, events, ledger, market_context, memory_learning, policy_engine, recovery_planner
from app.services import simulator as sim_service
from app.services.ledger import add_dependency

log = logging.getLogger("rewind.orchestrator")

TRANSITIONS = {
    "DETECTED": {"INVESTIGATING", "INSUFFICIENT_EVIDENCE", "FAILED"},
    "INVESTIGATING": {"IMPACT_TRACED", "INSUFFICIENT_EVIDENCE", "FAILED"},
    "IMPACT_TRACED": {"PLANNING", "FAILED"},
    "PLANNING": {"SIMULATING", "FAILED"},
    "SIMULATING": {"VALIDATING", "FAILED"},
    "VALIDATING": {"EXECUTING", "AWAITING_APPROVAL", "INSUFFICIENT_EVIDENCE", "REJECTED", "FAILED"},
    "AWAITING_APPROVAL": {"EXECUTING", "REJECTED", "STALE_STATE", "FAILED"},
    "EXECUTING": {"MEMORY_UPDATING", "STALE_STATE", "FAILED"},
    "MEMORY_UPDATING": {"RECOVERED", "MEMORY_SYNC_PENDING", "FAILED"},
    "MEMORY_SYNC_PENDING": {"MEMORY_UPDATING", "RECOVERED"},
    "STALE_STATE": set(), "FAILED": set(), "REJECTED": set(), "INSUFFICIENT_EVIDENCE": set(), "RECOVERED": set(),
}
TERMINAL = set(ledger.TERMINAL_INCIDENT_STATUSES)  # RECOVERED, FAILED, STALE_STATE, REJECTED, INSUFFICIENT_EVIDENCE
_running: set[str] = set()
_running_lock = threading.Lock()


class TransitionError(RuntimeError):
    pass


def _usd(c: int) -> str:
    return f"${c / 100:,.0f}"


def _pace():
    ms = get_settings().demo_step_delay_ms
    if ms > 0:
        time.sleep(ms / 1000)


def transition(tenant_id: str, incident_id: str, new: str, **fields) -> dict:
    db = get_db()
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
    cur = inc["status"]
    if new not in TRANSITIONS.get(cur, set()):
        raise TransitionError(f"illegal transition {cur} → {new}")
    upd = {"status": new, **fields}
    if new in TERMINAL:
        upd["resolved_at"] = utcnow()
    r = db.incidents.update_one({"_id": inc["_id"], "status": cur},
                                {"$set": upd, "$push": {"stage_history": {"status": new, "at": utcnow()}}})
    if r.matched_count != 1:
        raise TransitionError(f"concurrent transition from {cur}")
    return db.incidents.find_one({"_id": inc["_id"]})


def start_recovery_async(tenant_id: str, incident_id: str) -> None:
    with _running_lock:
        if incident_id in _running:
            return
        _running.add(incident_id)

    def _run():
        try:
            run_recovery(tenant_id, incident_id)
        finally:
            with _running_lock:
                _running.discard(incident_id)

    threading.Thread(target=_run, name=f"recovery-{incident_id}", daemon=True).start()


def run_recovery(tenant_id: str, incident_id: str) -> dict:
    try:
        return _run_recovery(tenant_id, incident_id)
    except ledger.StaleStateError as e:
        _fail(tenant_id, incident_id, "STALE_STATE", f"Stale financial state: {e}")
    except Exception as e:  # noqa: BLE001
        log.exception("recovery failed")
        _fail(tenant_id, incident_id, "FAILED", f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-1500:])
    return strip_id(get_db().incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}))


def _fail(tenant_id, incident_id, status, msg, tb=None):
    db = get_db()
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
    if inc is None or inc["status"] in TERMINAL:
        return
    committed = db.recovery_executions.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) is not None
    if committed:
        # The ledger repair is in; only post-commit bookkeeping failed.  Never report the incident as FAILED —
        # park it where retry_memory_sync will pick it up (the outbox row was written with the commit).
        if inc["status"] == "MEMORY_SYNC_PENDING":
            return
        status = "MEMORY_SYNC_PENDING"
        upd = {"status": status, "error": msg, "error_trace": tb}
    else:
        upd = {"status": status, "error": msg, "error_trace": tb, "resolved_at": utcnow()}
    r = db.incidents.update_one({"_id": inc["_id"], "status": inc["status"]},
                                {"$set": upd, "$push": {"stage_history": {"status": status, "at": utcnow()}}})
    if r.matched_count != 1:
        log.warning("incident %s changed state concurrently; not overwriting with %s", incident_id, status)
        return
    events.emit(tenant_id, (f"Recovery {status.replace('_', ' ').lower()}" if not committed
                            else "Repair committed; post-commit step failed — memory sync pending"),
                incident_id=incident_id, stage=status, type="recovery_failed", level="error", detail=msg[:400])


def _run_recovery(tenant_id: str, incident_id: str) -> dict:
    db = get_db()
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
    if inc["status"] != "DETECTED":
        return strip_id(inc)
    _pace()

    # ------------------------------------------------------------------ INVESTIGATING
    inc = transition(tenant_id, incident_id, "INVESTIGATING")
    events.emit(tenant_id, "Investigating contradiction", incident_id=incident_id, stage="INVESTIGATING", type="stage",
                detail="Loading evidence, the original decision, and the customer memories it relied on")
    ev = [strip_id(e) for e in db.evidence.find({"tenant_id": tenant_id, "evidence_id": {"$in": inc["evidence_ids"]}})]
    verified_ev = next((e for e in ev if e.get("verified")), None)
    if verified_ev is None:
        transition(tenant_id, incident_id, "INSUFFICIENT_EVIDENCE")
        events.emit(tenant_id, "Insufficient evidence — requesting clarification", incident_id=incident_id,
                    stage="INSUFFICIENT_EVIDENCE", level="warning", type="clarification",
                    detail="Corrective information is not from a trusted, verified source; no financial change will be made")
        return strip_id(db.incidents.find_one({"incident_id": incident_id}))
    alloc = strip_id(db.payment_allocations.find_one({"tenant_id": tenant_id, "allocation_id": inc["wrong_allocation_id"]}))
    action = strip_id(db.agent_actions.find_one({"tenant_id": tenant_id, "action_id": inc.get("original_action_id")})) or {}
    payment = strip_id(db.payments.find_one({"tenant_id": tenant_id, "payment_id": inc["payment_id"]}))
    customer = db.customers.find_one({"tenant_id": tenant_id, "customer_id": inc["customer_id"]}) or {}
    events.emit(tenant_id, f"Original decision {action.get('action_id')} used memories: {', '.join(action.get('memory_ids', [])) or 'none'}",
                incident_id=incident_id, stage="INVESTIGATING", type="provenance",
                detail=f"{action.get('agent_id')} ({action.get('agent_version', '')}): {action.get('explanation', '')[:200]}")
    recall = memory_learning.recall_for_agent(
        tenant_id, inc["customer_id"], f"{customer.get('name', '')} payment allocation memory invoice heuristic remittance",
        agent="rewind", incident_id=incident_id)
    action_mems = [strip_id(m) for m in db.memory_records.find({"tenant_id": tenant_id, "memory_id": {"$in": action.get("memory_ids", [])}})]
    retrieved = {m["memory_id"]: m for m in recall["memories"]}
    for m in action_mems:
        retrieved.setdefault(m["memory_id"], {"memory_id": m["memory_id"], "content": m["content"], "status": m["status"],
                                              "memory_type": m["memory_type"], "verified": m.get("verified"),
                                              "provider": "registry (decision provenance)", "score": None})
    ctx = {"tenant_id": tenant_id, "incident_id": incident_id, "payment": payment, "current_allocation": alloc,
           "verified_evidence": verified_ev, "original_action": action, "retrieved_memories": list(retrieved.values()),
           "affected_entities": [alloc["allocation_id"], inc["wrong_invoice_id"], inc["correct_invoice_id"]],
           "contradiction": inc["contradiction"]}
    investigation, prov = providers.reason("investigate", ctx)
    known = set(retrieved)
    suspected = [m for m in investigation.suspected_memory_ids if m in known]
    roots = [m for m in action.get("memory_ids", []) if m in suspected] or list(action.get("memory_ids", []))
    inv_doc = {**investigation.model_dump(), "suspected_memory_ids": suspected or roots, "provider": prov["provider"],
               "mode": prov["mode"], "model": prov.get("model"), "fallback": prov.get("fallback", False),
               "fallback_error": prov.get("error"), "contradiction": inc["contradiction"],
               "retrieved_memories": list(retrieved.values()), "memory_provider": recall["provider"],
               "memory_mode": recall["mode"]}
    db.incidents.update_one({"_id": inc["_id"]}, {"$set": {"investigation": inv_doc, "root_memory_ids": roots}})
    for r in roots:
        add_dependency(tenant_id, incident_id, "incident", r, "memory", "INCIDENT_ROOT_MEMORY", incident_id=incident_id)
    events.emit(tenant_id, f"Identified root cause: {', '.join(roots) or 'unknown memory'}", incident_id=incident_id,
                stage="INVESTIGATING", type="root_cause", level="error",
                detail=f"{investigation.summary} [{prov['provider']} {prov['mode']}{' fallback' if prov.get('fallback') else ''}]")
    _pace()

    # ------------------------------------------------------------------ IMPACT_TRACED
    snapshot_ctx = {"incident_id": incident_id, "payment_id": inc["payment_id"], "verified_invoice_id": inc["correct_invoice_id"],
                    "evidence_ids": inc["evidence_ids"],
                    "verified_amount_cents": int(inc.get("verified_amount_cents") or inc["misallocated_amount_cents"]),
                    "customer_id": inc.get("customer_id")}
    market = market_context.pinned_for_snapshot(ledger.as_of())
    if market:
        snapshot_ctx["market"] = market
        db.incidents.update_one({"_id": inc["_id"]}, {"$set": {"market_context": market}})
        live = market.get("mode") == "LIVE"
        events.emit(tenant_id, f"Pinned market context {market['context_id']} via {market['provider']} ({market['mode']})",
                    incident_id=incident_id, stage="IMPACT_TRACED", agent="treasury-agent", type="market_context",
                    level="info",
                    detail=(f"{'SOFR' if live else 'Cost of capital'} {market['cost_of_capital_bps'] / 100:.2f}%"
                            f"{' (effective ' + market['sofr_effective_date'] + ')' if market.get('sofr_effective_date') else ' (labelled default)'}"
                            f" · {len(market.get('fed_holidays', []))} Federal Reserve holidays for business-day settlement"
                            f" · content hash {market['content_hash'][:12]}"),
                    data={"market": market})
    snap_pre = ledger.build_snapshot(tenant_id, snapshot_ctx)
    corrected_fc = _corrected_forecast_preview(snap_pre, inc)
    br = dependency_graph.blast_radius(tenant_id, roots, inc["payment_id"], inc["wrong_invoice_id"], inc["correct_invoice_id"],
                                       forecast_impact=corrected_fc)
    affected_ids = [a["node_id"] for a in br["affected"]]
    inc = transition(tenant_id, incident_id, "IMPACT_TRACED", blast_radius={k: v for k, v in br.items() if k != "edges"},
                     affected_entity_ids=affected_ids, misallocated_amount_cents=br["misallocated_amount_cents"] or inc["misallocated_amount_cents"])
    events.emit(tenant_id, f"Traced blast radius: {len(affected_ids)} affected entities via {br['traversal_method']}",
                incident_id=incident_id, stage="IMPACT_TRACED", type="impact", level="warning",
                detail=(f"Misallocated {_usd(br['misallocated_amount_cents'])} (deduplicated by {br['dedup_basis']}; naive sum "
                        f"{_usd(br['naive_sum_cents'])}) · pending reminder exposure {_usd(br['potential_exposure_cents'])} · "
                        f"realized loss {_usd(0)} · forecast timing distorted"),
                data={"affected": affected_ids})
    _pace()

    # ------------------------------------------------------------------ PLANNING
    inc = transition(tenant_id, incident_id, "PLANNING")
    snapshot = ledger.build_snapshot(tenant_id, snapshot_ctx)
    base_hash = sim.snapshot_hash(snapshot)
    pending_cols = [strip_id(c) for c in db.collection_actions.find({"tenant_id": tenant_id, "status": "PENDING"})]
    plan_ctx = {"tenant_id": tenant_id, "incident_id": incident_id, "payment": payment, "wrong_allocation": alloc,
                "verified_invoice_id": inc["correct_invoice_id"], "evidence_ids": inc["evidence_ids"],
                "suspected_memory_ids": roots, "pending_collection_actions": pending_cols,
                "invoices": snapshot["invoices"], "operation_vocabulary": list(sim.ALLOWED_OPS),
                "policy_summary": snapshot["policy"]}
    cands, pprov = recovery_planner.generate_candidates(plan_ctx)
    plans = recovery_planner.finalise(cands, tenant_id=tenant_id, incident_id=incident_id, base_hash=base_hash,
                                      base_state_version=snapshot["state_version"], snapshot_context=snapshot_ctx)
    for p in plans:
        db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": p["plan_id"]},
                                     {"$set": {**p, "created_at": utcnow()}}, upsert=True)
    db.incidents.update_one({"_id": inc["_id"]}, {"$set": {"base_state_version": snapshot["state_version"],
                                                           "base_snapshot_hash": base_hash, "planner": pprov}})
    events.emit(tenant_id, f"Generated {len(plans)} candidate recovery strategies", incident_id=incident_id, stage="PLANNING",
                type="plans", detail=" · ".join(f"{p['label']}: {p['strategy_name']} ({p['source']}, {len(p['operations'])} ops)" for p in plans)
                + f" [{pprov['provider']} {pprov['mode']}{' fallback' if pprov.get('fallback') else ''}]",
                data={"snapshot_sha256": base_hash})
    _pace()

    # ------------------------------------------------------------------ SIMULATING
    inc = transition(tenant_id, incident_id, "SIMULATING")
    sbp = providers.sandbox()
    events.emit(tenant_id, f"Forking {len(plans)} isolated environments ({sbp.name}, {sbp.mode})", incident_id=incident_id,
                stage="SIMULATING", type="sandbox",
                detail=f"Canonical snapshot sha256 {base_hash[:16]}… → baseline → one branch per plan; branches hold copied synthetic state only")
    run = sim_service.run_in_sandboxes(tenant_id, incident_id, snapshot, plans)
    branches = {b["plan_id"]: b for b in run["branches"]}
    events.emit(tenant_id, f"Sandbox branches finished on {run['provider']} ({run['mode']})", incident_id=incident_id,
                stage="SIMULATING", type="sandbox", level="success" if not run.get("fallback_from") else "warning",
                detail=f"baseline {run['baseline_id']} · " + " · ".join(
                    f"{p['label']}→{branches.get(p['plan_id'], {}).get('environment_id')} ({branches.get(p['plan_id'], {}).get('duration_ms')} ms)"
                    for p in plans) + f" · total {run.get('total_ms')} ms")
    _pace()

    # ------------------------------------------------------------------ VALIDATING
    inc = transition(tenant_id, incident_id, "VALIDATING")
    evaluated = []
    for p in plans:
        b = branches.get(p["plan_id"])
        res = sim_service.authoritative_validate(snapshot, p, b)
        pol = policy_engine.evaluate(tenant_id, p["operations"], verdict=res["verdict"],
                                     evidence_verified=bool(verified_ev.get("verified")), sim_result=res)
        requires_approval = pol["decision"] in (policy_engine.REQUIRE_APPROVAL, policy_engine.REQUEST_CLARIFICATION)
        failed = [r["code"] for r in res["validation_results"] if not r["passed"] and r["severity"] == "HARD"]
        upd = {
            "simulation_provider": run["provider"], "simulation_mode": run["mode"], "sandbox_id": b.get("environment_id") if b else None,
            "baseline_id": run["baseline_id"], "validation_results": res["validation_results"],
            "hard_failures": res["hard_failures"], "verdict": res["verdict"], "sandbox_verdict": res.get("sandbox_verdict"),
            "diff": {k: v for k, v in res["diff"].items()}, "executed_operations": res["executed_operations"],
            "estimated_cost_cents": res["estimated_cost_cents"], "cost_breakdown": res["cost_breakdown"],
            "requires_approval": requires_approval, "approval_reasons": pol["reasons"], "policy_decision": pol["decision"],
            "execution_duration_ms": (b or {}).get("duration_ms"), "result_state_hash": res["result_state_hash"],
            "authoritative_check": res["authoritative_check"], "failed_checks": failed,
            "status": "REJECTED" if res["verdict"] == "FAIL" else "CANDIDATE",
            "sandbox_error": (b or {}).get("error"), "fallback_from": run.get("fallback_from"),
        }
        db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": p["plan_id"]}, {"$set": upd})
        p.update(upd)
        evaluated.append((p, res, pol))
        lvl = "error" if res["verdict"] == "FAIL" else ("warning" if res["verdict"] == "REVIEW" or requires_approval else "success")
        title = {"FAIL": f"Rejected {p['label']} ({p['strategy_name']}): {', '.join(failed[:3])}",
                 "REVIEW": f"{p['label']} ({p['strategy_name']}) valid but needs review",
                 "PASS": f"Verified {p['label']} ({p['strategy_name']}): all hard invariants pass"}[res["verdict"]]
        events.emit(tenant_id, title, incident_id=incident_id, stage="VALIDATING", type="validation", level=lvl,
                    detail=(f"cash {_usd(res['diff']['cash_before_cents'])}→{_usd(res['diff']['cash_after_cents'])}, "
                            f"payment allocated {_usd(res['diff']['payment_allocated_after_cents'] or 0)}, cost {_usd(res['estimated_cost_cents'])}, "
                            f"sandbox hash match {res['authoritative_check']['result_hash_match']} · policy {pol['decision']}"))

    eligible = [(p, r, pol) for p, r, pol in evaluated if r["verdict"] != "FAIL" and pol["decision"] != policy_engine.DENY]
    if not eligible:
        transition(tenant_id, incident_id, "FAILED", error="No candidate plan passed hard invariants")
        events.emit(tenant_id, "No eligible recovery plan", incident_id=incident_id, stage="FAILED", level="error", type="selection")
        return strip_id(db.incidents.find_one({"incident_id": incident_id}))
    # lowest expected cost among valid plans, then prefer plans not needing approval
    # A clean simulator PASS always outranks a REVIEW verdict; cost only breaks ties within a verdict class.
    eligible.sort(key=lambda t: (0 if t[1]["verdict"] == "PASS" else 1, t[1]["estimated_cost_cents"],
                                 t[0]["requires_approval"], t[0]["label"]))
    sel, sel_res, sel_pol = eligible[0]
    expl, eprov = providers.reason("explain_selection", {
        "plans": [{"label": p["label"], "strategy_name": p["strategy_name"], "verdict": p["verdict"], "failed_checks": p["failed_checks"],
                   "requires_approval": p["requires_approval"], "estimated_cost_cents": p["estimated_cost_cents"]} for p, _, _ in evaluated],
        "selected_label": sel["label"], "policy_decision": sel_pol["decision"]})
    for p, _, _ in evaluated:
        if p["plan_id"] != sel["plan_id"] and p["status"] != "REJECTED":
            db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": p["plan_id"]}, {"$set": {"status": "NOT_SELECTED"}})
    db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": sel["plan_id"]}, {"$set": {"status": "SELECTED"}})
    prefs = [m for m in memory_learning.recall_for_agent(tenant_id, None, "human intervention notification preference approval review",
                                                         agent="policy", incident_id=incident_id)["memories"]
             if m["memory_type"] == "PREFERENCE"]
    sel_pol["preferences_retrieved"] = [{"memory_id": m["memory_id"], "content": m["content"], "advisory_only": True} for m in prefs]
    # Gemini Decision 1: advisory, escalation-only risk gate (deterministic policy stays authoritative).
    from app.integrations import gemini_decisions

    gate = providers.decision_gate().evaluate(
        gemini_decisions.action_text(sel, strip_id(inc), sel_res, sel_pol.get("tenant_policy") or {}, True),
        int((sel_pol.get("tenant_policy") or {}).get("autonomous_reallocation_limit_cents") or 0))
    deterministic_decision = sel_pol["decision"]
    why = gemini_decisions.escalation(gate, deterministic_decision)
    gate["escalated"] = bool(why)
    gate["escalation_reason"] = why
    if why:
        sel_pol["decision"] = policy_engine.REQUIRE_APPROVAL
        sel_pol["reasons"] = list(sel_pol["reasons"]) + [f"Escalated by advisory risk gate: {why}"]
        sel_pol["approver_role"] = sel_pol.get("approver_role") or (sel_pol.get("tenant_policy") or {}).get("approver_role") or "controller"
        db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": sel["plan_id"]},
                                     {"$set": {"requires_approval": True, "policy_decision": sel_pol["decision"]}})
    if gate.get("evaluated"):
        events.emit(tenant_id, f"Gemini Decision 1 risk gate: route {gate['route']} "
                    f"(within-policy p={gate['within_policy_probability']:.2f})", incident_id=incident_id, stage="VALIDATING",
                    agent="policy", type="decision_gate", level="warning" if why else "info",
                    detail=(f"{gate['latency_ms']} ms · route probabilities "
                            + ", ".join(f"{k} {v:.2f}" for k, v in sorted(gate['route_probabilities'].items(), key=lambda kv: -kv[1]))
                            + (f" · ESCALATED: {why}" if why else " · deterministic decision unchanged")
                            + " · advisory, calibration not validated"),
                    data={"decision_gate": gate})
    policy_doc = {"decision": sel_pol["decision"], "plan_id": sel["plan_id"], "reasons": sel_pol["reasons"],
                  "decision_gate": gate, "deterministic_decision": deterministic_decision,
                  "tenant_policy": sel_pol["tenant_policy"], "preferences_retrieved": sel_pol["preferences_retrieved"],
                  "approver_role": sel_pol["approver_role"], "amount_cents": sel_pol["amount_cents"],
                  "selection_explanation": expl.model_dump(), "explainer": eprov}
    db.incidents.update_one({"_id": inc["_id"]}, {"$set": {"selected_plan_id": sel["plan_id"], "policy": policy_doc,
                                                           "policy_decision": sel_pol["decision"]}})
    events.emit(tenant_id, f"Selected plan {sel['label']} — {sel['strategy_name']}", incident_id=incident_id, stage="VALIDATING",
                type="selection", level="success", detail=expl.explanation)
    events.emit(tenant_id, f"Checked {tenant_id} authorization: {sel_pol['decision']}", incident_id=incident_id,
                stage="VALIDATING", agent="policy", type="policy",
                level="success" if sel_pol["decision"] == "AUTO_EXECUTE" else "warning",
                detail=" · ".join(sel_pol["reasons"]) + (f" · advisory preference: {prefs[0]['content'][:120]}" if prefs else ""))
    _pace()

    if sel_pol["decision"] == policy_engine.AUTO_EXECUTE:
        return execute(tenant_id, incident_id)
    if sel_pol["decision"] == policy_engine.REQUEST_CLARIFICATION:
        transition(tenant_id, incident_id, "INSUFFICIENT_EVIDENCE")
        return strip_id(db.incidents.find_one({"incident_id": incident_id}))
    appr = approvals.create(tenant_id, strip_id(inc), sel, sel_pol, sel_res)
    transition(tenant_id, incident_id, "AWAITING_APPROVAL", approval_id=appr["approval_id"])
    db.recovery_plans.update_one({"tenant_id": tenant_id, "plan_id": sel["plan_id"]}, {"$set": {"status": "AWAITING_APPROVAL"}})
    events.emit(tenant_id, f"Human approval requested ({appr['required_role']})", incident_id=incident_id,
                stage="AWAITING_APPROVAL", agent="policy", type="approval_requested", level="warning",
                detail=f"{appr['question']} · expires {iso(appr['expires_at']) if not isinstance(appr['expires_at'], str) else appr['expires_at']}")
    return strip_id(db.incidents.find_one({"incident_id": incident_id}))


def _corrected_forecast_preview(snapshot: dict, inc: dict) -> dict:
    invs = []
    for i in snapshot["invoices"]:
        i = dict(i)
        if i["invoice_id"] == inc["wrong_invoice_id"]:
            i["outstanding_amount_cents"] += inc["misallocated_amount_cents"]
        elif i["invoice_id"] == inc["correct_invoice_id"]:
            i["outstanding_amount_cents"] -= inc["misallocated_amount_cents"]
        invs.append(i)
    market = (snapshot.get("context") or {}).get("market") or {}
    corrected = sim.compute_forecast(invs, snapshot["as_of"], market.get("fed_holidays") if market else None)
    before = snapshot.get("forecast") or {}
    return {"before_weighted_cents": before.get("weighted_expected_cents"), "corrected_weighted_cents": corrected["weighted_expected_cents"],
            "before_lines": before.get("lines"), "corrected_lines": corrected["lines"],
            "timing_shift": "; ".join(f"{l['invoice_id']} expected {l['expected_date']} @ {l['confidence_bps'] / 100:.0f}%" for l in corrected["lines"])}


def execute(tenant_id: str, incident_id: str, approval_id: str | None = None) -> dict:
    db = get_db()
    inc = transition(tenant_id, incident_id, "EXECUTING")
    plan = db.recovery_plans.find_one({"tenant_id": tenant_id, "plan_id": inc["selected_plan_id"]})
    events.emit(tenant_id, f"Executing plan {plan['label']} in a MongoDB multi-document transaction", incident_id=incident_id,
                stage="EXECUTING", type="stage",
                detail="Re-validating against authoritative state inside the transaction (state version, snapshot hash, invariants, approval scope)")

    def authorize(session, result):
        pol = policy_engine.evaluate(tenant_id, plan["operations"], verdict=result["verdict"], evidence_verified=True,
                                     sim_result=result, session=session)
        if pol["decision"] == policy_engine.AUTO_EXECUTE and approval_id is None:
            return
        if approval_id is None:
            raise ledger.CommitRejected(f"policy requires {pol['decision']} but no approval was supplied")
        approvals.consume_in_txn(session, tenant_id, approval_id, plan, ledger.get_state_version(tenant_id, session=session))

    try:
        execution = ledger.commit_plan(tenant_id, strip_id(inc), plan,
                                       approval={"approval_id": approval_id} if approval_id else None, authorize=authorize)
    except ledger.StaleStateError as e:
        transition(tenant_id, incident_id, "STALE_STATE", error=str(e))
        events.emit(tenant_id, "Commit rejected: stale financial state", incident_id=incident_id, stage="STALE_STATE",
                    level="error", type="stale", detail=f"{e}. The plan must be re-simulated against current state.")
        return strip_id(db.incidents.find_one({"incident_id": incident_id}))
    except Exception as e:  # noqa: BLE001 - ApprovalError, CommitRejected, ... : the transaction rolled back
        err = f"{type(e).__name__}: {e}"
        log.warning("commit rejected for %s: %s", incident_id, err)
        if db.recovery_executions.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) is None:
            db.recovery_plans.update_one({"_id": plan["_id"]}, {"$set": {"status": "COMMIT_REJECTED", "commit_error": err}})
            transition(tenant_id, incident_id, "FAILED", error=f"Commit rejected, no financial change made: {err}")
            events.emit(tenant_id, "Commit rejected inside the transaction — no financial change made",
                        incident_id=incident_id, stage="FAILED", level="error", type="commit_rejected",
                        detail=f"{err}. The ledger is unchanged; a new recovery must be started from fresh evidence.")
        raise  # the incident is in a defined state; callers still learn why the commit was refused
    db.recovery_plans.update_one({"_id": plan["_id"]}, {"$set": {"status": "EXECUTED", "executed_at": utcnow()}})
    db.incidents.update_one({"_id": inc["_id"]}, {"$set": {"execution": execution}})
    _pace()
    inc = transition(tenant_id, incident_id, "MEMORY_UPDATING")
    events.emit(tenant_id, "Writing validated lesson to shared memory", incident_id=incident_id, stage="MEMORY_UPDATING",
                type="stage", detail="Transactional outbox entry created with the commit; delivering to the memory provider")
    return finish_memory(tenant_id, incident_id)


def finish_memory(tenant_id: str, incident_id: str) -> dict:
    db = get_db()
    memory_learning.process_outbox(tenant_id, incident_id)
    # Done when the commit's outbox rows exist and none is left undelivered (also covers a crash after
    # delivery but before the state change, when there is nothing left to process).
    q = {"tenant_id": tenant_id, "incident_id": incident_id}
    ok = (db.memory_outbox.count_documents(q) > 0
          and db.memory_outbox.count_documents({**q, "status": {"$ne": "DONE"}}) == 0)
    inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
    if ok:
        if inc["status"] == "MEMORY_SYNC_PENDING":
            transition(tenant_id, incident_id, "MEMORY_UPDATING")
        transition(tenant_id, incident_id, "RECOVERED")
        events.emit(tenant_id, "Incident recovered", incident_id=incident_id, stage="RECOVERED", type="recovered", level="success",
                    detail="Financial state repaired, history preserved, dependent actions corrected, memory improved")
    elif inc["status"] == "MEMORY_UPDATING":
        transition(tenant_id, incident_id, "MEMORY_SYNC_PENDING")
    return strip_id(db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}))


def retry_memory_sync(tenant_id: str) -> list[dict]:
    db = get_db()
    out = []
    for inc in db.incidents.find({"tenant_id": tenant_id, "status": "MEMORY_SYNC_PENDING"}):
        out.append(finish_memory(tenant_id, inc["incident_id"]))
    return out


def resume_after_approval(tenant_id: str, incident_id: str, approval_id: str) -> dict:
    db = get_db()
    try:
        return execute(tenant_id, incident_id, approval_id=approval_id)
    except Exception as e:  # noqa: BLE001 - never strand the incident mid-execution
        inc = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) or {}
        started = inc.get("status") in ("EXECUTING", "MEMORY_UPDATING") or db.recovery_executions.find_one(
            {"tenant_id": tenant_id, "incident_id": incident_id}) is not None
        if inc.get("status") in TERMINAL or (isinstance(e, TransitionError) and not started):
            # already moved to a defined state by execute(), or nothing was started (not AWAITING_APPROVAL)
            raise
        log.exception("resume after approval failed")
        _fail(tenant_id, incident_id, "FAILED", f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-1500:])
        return strip_id(get_db().incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}))
