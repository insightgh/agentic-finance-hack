"""Demo workflows: create the original incident, deliver corrective evidence, and the learning test."""
from __future__ import annotations

import time
import uuid

from app.fixtures import scenarios
from app.fixtures.seed import issue_invoice, publish_remittance
from app.integrations import providers
from app.integrations.mongodb_adapter import get_db, strip_id, utcnow
from app.services import agents, events, ledger
from app.services.incident_detector import handle_new_evidence, watcher


class DemoError(RuntimeError):
    pass


def create_incident(tenant_id: str) -> dict:
    db = get_db()
    pay = scenarios.incident_payment()
    exists_msg = "The incident already exists for this tenant — reset the demo to run it again."
    # Fast path only; the authoritative guard is the over-allocation check inside commit_allocation_decision's
    # transaction, which makes a concurrent second request fail instead of allocating PAY-9001 twice.
    if db.payment_allocations.find_one({"tenant_id": tenant_id, "payment_id": pay["payment_id"]}):
        raise DemoError(exists_msg)
    agents.receive_payment(tenant_id, pay)
    # Pre-Rewind accounting agent (legacy behaviour) — retrieves customer memory and follows it.
    d = agents.decide_allocation(tenant_id, pay, mode="legacy", session_id=f"acct-legacy-{uuid.uuid4().hex[:6]}")
    try:
        act = agents.commit_allocation_decision(tenant_id, pay, d, agent_version="accounting-agent v0 (pre-Rewind, legacy memory use)")
    except ledger.CommitRejected as e:
        if agents.payment_allocated_cents(tenant_id, pay["payment_id"]) > 0:
            raise DemoError(f"{exists_msg} ({e})") from e
        raise
    cols = agents.run_collections_agent(tenant_id)
    fc = agents.run_treasury_agent(tenant_id, note="after cash application")
    alloc = db.payment_allocations.find_one({"tenant_id": tenant_id, "payment_id": pay["payment_id"], "status": "ACTIVE"})
    return {"payment_id": pay["payment_id"], "decision": d["decision"], "invoice_id": d["invoice_id"],
            "allocation_id": alloc["allocation_id"] if alloc else None, "accounting_action": act["action_id"],
            "memory_ids_used": d["memory_ids_used"], "reasoning": d["reasoning"],
            "collection_actions": [c["collection_action_id"] for c in cols], "forecast_id": fc.get("forecast_id"),
            "state_version": ledger.get_state_version(tenant_id)}


def submit_evidence(tenant_id: str) -> dict:
    db = get_db()
    r = scenarios.corrective_remittance()
    if not db.payments.find_one({"tenant_id": tenant_id, "payment_id": r["content"]["payment_id"]}):
        raise DemoError("Create the financial incident first.")
    ev, created = publish_remittance(tenant_id, r["content"], r["related_entity_ids"])
    events.emit(tenant_id, "Verified remittance received from bank feed", agent="system", type="evidence_received",
                detail=f"{ev['evidence_id']} · {ev['source_identifier']} · {ev['verification']}" + ("" if created else " (duplicate delivery ignored)"))
    detection_key = f"{ev['evidence_id']}:{r['content']['payment_id']}"
    via = "direct"
    inc = None
    if watcher.active and created:
        deadline = time.time() + 4
        while time.time() < deadline:
            inc = db.incidents.find_one({"tenant_id": tenant_id, "detection_key": detection_key})
            if inc:
                via = "change_stream"
                break
            time.sleep(0.1)
    if inc is None:
        inc = handle_new_evidence(tenant_id, ev, via="direct")
        via = "direct" if inc else via
    return {"evidence_id": ev["evidence_id"], "incident_id": (inc or {}).get("incident_id"), "detection": via,
            "duplicate_delivery": not created}


def run_learning_test(tenant_id: str) -> dict:
    db = get_db()
    existing = db.learning_runs.find_one({"tenant_id": tenant_id}, sort=[("created_at", -1)])
    session_id = f"sess-{uuid.uuid4().hex[:8]}"
    cases = []
    for sc in scenarios.learning_scenarios():
        pay = sc["payment"]
        if db.payments.find_one({"tenant_id": tenant_id, "payment_id": pay["payment_id"]}):
            if existing:
                out = strip_id(existing)
                out["replayed"] = True
                return out
            raise DemoError("Learning scenario payments already exist — reset the demo to rerun.")
        for inv in sc["invoices"]:
            issue_invoice(tenant_id, inv)
        ledger.bump_state_version(tenant_id)
        if sc["remittance"]:
            publish_remittance(tenant_id, {"payment_id": pay["payment_id"], "customer_id": pay["customer_id"],
                                           "invoice_id": sc["remittance"]["invoice_id"], "amount_cents": pay["amount_cents"],
                                           "currency": "USD", "remittance_reference": sc["remittance"]["remittance_reference"],
                                           "note": sc["remittance"]["note"]},
                               [pay["payment_id"], sc["remittance"]["invoice_id"]])
        agents.receive_payment(tenant_id, pay)
        events.emit(tenant_id, f"Learning test: new incident {pay['payment_id']} (unseen invoices)", agent="system",
                    type="learning_case", detail=sc["description"])
        # Baseline: the pre-Rewind agent with the pre-incident memory state (heuristic, no lesson). Dry run.
        heur = scenarios.heuristic_memory(tenant_id)
        baseline_mem = [{"memory_id": heur["memory_id"], "content": heur["content"], "memory_type": "HEURISTIC",
                         "status": "UNVERIFIED", "verified": False, "can_authorize": False, "directive": heur["directive"],
                         "provider": "pre-incident snapshot", "score": None}]
        base = agents.decide_allocation(tenant_id, pay, mode="legacy", session_id=None, memories_override=baseline_mem, emit=False)
        # Rewind: fresh agent session, live memory retrieval, guarded execution, real commit.
        rw = agents.decide_allocation(tenant_id, pay, mode="guarded", session_id=session_id)
        act = agents.commit_allocation_decision(tenant_id, pay, rw, agent_version="accounting-agent v1 (Rewind memory + guardrails)")
        exp_inv, exp_dec = sc["expected_invoice_id"], sc["expected_decision"]

        def correct(d):
            return d["decision"] == exp_dec and (d["invoice_id"] == exp_inv if exp_dec == "APPLY" else True)

        cases.append({
            "case_id": sc["case_id"], "description": sc["description"],
            "payment": {k: pay[k] for k in ("payment_id", "amount_cents", "original_memo")},
            "candidate_invoices": [{"invoice_id": i["invoice_id"], "amount_cents": i["original_amount_cents"], "due_date": i["due_date"],
                                    "issue_date": i["issue_date"]} for i in sc["invoices"]],
            "baseline": {"decision": base["decision"], "invoice_id": base["invoice_id"], "correct": correct(base),
                         "memory_ids_used": base["memory_ids_used"], "rationale": base["rationale"],
                         "reasoning": base["reasoning"]},
            "rewind": {"decision": rw["decision"], "invoice_id": rw["invoice_id"], "correct": correct(rw),
                       "memory_ids_used": rw["memory_ids_used"], "ignored_memory_ids": rw["ignored_memory_ids"],
                       "evidence_ids_used": rw["evidence_ids_used"], "requested_clarification": bool(rw["request_clarification"]),
                       "rationale": rw["rationale"], "committed": True, "action_id": act["action_id"],
                       "reasoning": rw["reasoning"], "guardrail": rw["guardrail"]},
            "retrieved_memories": [{k: m.get(k) for k in ("memory_id", "content", "status", "memory_type", "provider", "score", "can_authorize")}
                                   for m in rw["retrieved_memories"]],
            "expected_invoice_id": exp_inv, "expected_decision": exp_dec,
        })
    agents.run_treasury_agent(tenant_id, note="after learning-test cash application")
    mp = providers.memory()
    run = {"run_id": f"LRN-{uuid.uuid4().hex[:8]}", "tenant_id": tenant_id, "session_id": session_id,
           "memory_provider": mp.name, "memory_mode": mp.mode, "reasoning_provider": providers.reasoning().name,
           "reasoning_mode": providers.reasoning().mode, "cases": cases,
           "summary": {"baseline_correct": sum(c["baseline"]["correct"] for c in cases),
                       "rewind_correct": sum(c["rewind"]["correct"] for c in cases), "cases": len(cases)},
           "created_at": utcnow()}
    db.learning_runs.insert_one(dict(run))
    events.emit(tenant_id, f"Learning test: Rewind {run['summary']['rewind_correct']}/{len(cases)} correct vs baseline "
                f"{run['summary']['baseline_correct']}/{len(cases)}", agent="rewind", type="learning_result",
                level="success" if run["summary"]["rewind_correct"] == len(cases) else "warning",
                detail=f"fresh session {session_id} · memory {mp.name} ({mp.mode})")
    return strip_id(run)


def metrics(tenant_id: str) -> dict:
    db = get_db()
    lv = ledger.ledger_view(tenant_id)
    incs = list(db.incidents.find({"tenant_id": tenant_id}))
    recovered = [i for i in incs if i["status"] == "RECOVERED"]
    execs = list(db.recovery_executions.find({"tenant_id": tenant_id}))
    plans = list(db.recovery_plans.find({"tenant_id": tenant_id}))
    lruns = list(db.learning_runs.find({"tenant_id": tenant_id}))
    lcases = [c for r in lruns for c in r.get("cases", [])]
    bench = db.benchmark_runs.find_one({}, sort=[("created_at", -1)])
    return {
        "tenant_id": tenant_id,
        "financial": {"cash_received_cents": lv["summary"]["cash_received_cents"],
                      "outstanding_receivables_cents": lv["summary"]["outstanding_receivables_cents"],
                      "misallocated_cents": lv["summary"]["misallocated_cents"],
                      "amount_corrected_cents": sum(i.get("misallocated_amount_cents", 0) for i in incs if i.get("execution"))},
        "behavior": {"incidents_total": len(incs), "incidents_recovered": len(recovered),
                     "autonomous_recoveries": sum(1 for e in execs if not e.get("approval_id")),
                     "human_interventions": lv["summary"]["human_interventions"],
                     "plans_simulated": sum(1 for p in plans if p.get("verdict")),
                     "plans_rejected_by_invariants": sum(1 for p in plans if p.get("verdict") == "FAIL"),
                     "lessons_learned": lv["summary"]["lessons_learned"], "learning_tests": len(lruns),
                     "learning_correct_rate_baseline": (sum(c["baseline"]["correct"] for c in lcases) / len(lcases)) if lcases else None,
                     "learning_correct_rate_rewind": (sum(c["rewind"]["correct"] for c in lcases) / len(lcases)) if lcases else None},
        "benchmark": strip_id(bench),
    }
