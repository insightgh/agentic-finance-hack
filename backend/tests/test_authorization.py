"""Authorization: tenant policy, scoped single-use approvals, evidence trust, policy administration."""
from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.config import get_settings
from app.fixtures import scenarios
from app.integrations.mongodb_adapter import utcnow
from app.routes import api
from app.services import approvals, evidence, incident_detector, ledger, policy_engine, recovery_orchestrator
from app.sim import rewind_sim as sim

pytestmark = pytest.mark.usefixtures("fresh_tenants")

USD60K = 6_000_000


def _policy_doc(db, tenant):
    return list(db.policies.find({"tenant_id": tenant}).sort("version", 1))


def _plan_sim(flow, tenant, inc, label):
    """Re-run a persisted plan through the trusted simulator against its own pinned snapshot context."""
    plan = flow.plans(tenant, inc["incident_id"])[label]
    snap = ledger.build_snapshot(tenant, plan["snapshot_context"])
    return plan, sim.simulate(snap, {"incident_id": inc["incident_id"], "plan_id": plan["plan_id"],
                                     "operations": plan["operations"], "plan_hash": plan["plan_hash"]})


# ------------------------------------------------------------------------------------------- tenant profiles
def test_acme_auto_resolves_60k_case_without_approval(flow, db):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED", inc.get("error")
    assert inc["policy_decision"] == "AUTO_EXECUTE"
    assert inc.get("approval_id") is None
    assert db.approvals.count_documents({"tenant_id": "acme"}) == 0
    assert inc["execution"]["approval_id"] is None
    assert any("within the autonomous limit" in r for r in inc["policy"]["reasons"])
    assert "EXECUTING" in [h["status"] for h in inc["stage_history"]]
    assert "AWAITING_APPROVAL" not in [h["status"] for h in inc["stage_history"]]


def test_borealis_requires_director_approval_then_recovers(flow, db):
    inc = flow.run("borealis")
    assert inc["status"] == "AWAITING_APPROVAL" and inc["policy_decision"] == "REQUIRE_APPROVAL"
    plan = flow.plans("borealis", inc["incident_id"])["B"]
    assert inc["selected_plan_id"] == plan["plan_id"] and plan["status"] == "AWAITING_APPROVAL"
    appr = flow.approval("borealis", inc["incident_id"])
    assert appr["approval_id"] == inc["approval_id"]
    assert appr["status"] == "PENDING" and appr["required_role"] == "director" and appr["scope"] == "ONE_TIME"
    assert (appr["plan_id"], appr["plan_hash"], appr["state_version"], appr["amount_cents"]) == \
        (plan["plan_id"], plan["plan_hash"], plan["base_state_version"], USD60K)
    assert appr["expires_at"] > utcnow()
    assert any("exceeds" in r for r in appr["reasons"])
    # nothing committed while waiting for the human
    assert db.recovery_executions.count_documents({"tenant_id": "borealis"}) == 0
    assert db.invoices.find_one({"tenant_id": "borealis", "invoice_id": "INV-1047"})["outstanding_amount_cents"] == USD60K

    out = flow.approve("borealis", appr["approval_id"])
    assert out["incident"]["status"] == "RECOVERED"
    assert out["approval"]["status"] == "CONSUMED"
    assert out["feedback_memory"] is None
    ex = db.recovery_executions.find_one({"tenant_id": "borealis"})
    assert ex["approval_id"] == appr["approval_id"] and ex["plan_hash"] == plan["plan_hash"]
    assert db.invoices.find_one({"tenant_id": "borealis", "invoice_id": "INV-1047"})["outstanding_amount_cents"] == 0


# ------------------------------------------------------------------------------------------- policy engine
@pytest.mark.parametrize("tenant", ["acme", "borealis"])
def test_refunds_require_approval(flow, tenant):
    inc = flow.detect(tenant)
    snap = ledger.build_snapshot(tenant, flow.context(inc))
    ops_c = [{"type": "REVERSE_ALLOCATION", "allocation_id": inc["wrong_allocation_id"]},
             {"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": USD60K},
             {"type": "RECALCULATE_FORECAST"}]
    res = sim.simulate(snap, {"incident_id": inc["incident_id"], "operations": ops_c})
    assert res["verdict"] == "REVIEW" and res["hard_failures"] == 0
    pol = policy_engine.evaluate(tenant, ops_c, verdict=res["verdict"], evidence_verified=True, sim_result=res)
    assert pol["decision"] == policy_engine.REQUIRE_APPROVAL
    assert any("refund" in r.lower() for r in pol["reasons"])
    # even a tiny refund (far under any autonomous limit) is never auto-executable
    tiny = [{"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": 100}]
    for verdict in ("PASS", "REVIEW"):
        assert policy_engine.evaluate(tenant, tiny, verdict=verdict, evidence_verified=True)["decision"] == \
            policy_engine.REQUIRE_APPROVAL


def test_unverified_evidence_is_never_auto_executed(flow, db):
    inc = flow.detect("acme")
    col = db.collection_actions.find_one({"tenant_id": "acme", "invoice_id": "INV-1047", "status": "PENDING"})
    plan_ops = [{"type": "REVERSE_ALLOCATION", "allocation_id": inc["wrong_allocation_id"]},
                {"type": "APPLY_PAYMENT", "payment_id": "PAY-9001", "invoice_id": "INV-1047", "amount_cents": USD60K},
                {"type": "CANCEL_PENDING_REMINDER", "collection_action_id": col["collection_action_id"]},
                {"type": "RECALCULATE_FORECAST"}]
    snap = ledger.build_snapshot("acme", flow.context(inc))
    res = sim.simulate(snap, {"incident_id": inc["incident_id"], "operations": plan_ops})
    assert res["verdict"] == "PASS", [r for r in res["validation_results"] if not r["passed"]]
    verified = policy_engine.evaluate("acme", plan_ops, verdict=res["verdict"], evidence_verified=True, sim_result=res)
    unverified = policy_engine.evaluate("acme", plan_ops, verdict=res["verdict"], evidence_verified=False, sim_result=res)
    assert verified["decision"] == policy_engine.AUTO_EXECUTE  # control: same plan, verified evidence
    assert unverified["decision"] != policy_engine.AUTO_EXECUTE
    assert unverified["decision"] == policy_engine.REQUEST_CLARIFICATION
    # a FAIL verdict is denied regardless of evidence
    assert policy_engine.evaluate("acme", plan_ops, verdict="FAIL", evidence_verified=True)["decision"] == policy_engine.DENY


def _untrusted(content):
    return evidence.issue_synthetic("BANK_REMITTANCE", "customer-email-forward", content, ["PAY-9001"])


def _bad_signature(content):
    env = evidence.issue_synthetic("BANK_REMITTANCE", scenarios.REMITTANCE_SOURCE, content, ["PAY-9001"])
    env["signature"] = "0" * 64
    return env


def _unsigned(content):
    env = evidence.issue_synthetic("BANK_REMITTANCE", scenarios.REMITTANCE_SOURCE, content, ["PAY-9001"])
    env.pop("signature")
    return env


def _tampered(content):
    env = evidence.issue_synthetic("BANK_REMITTANCE", scenarios.REMITTANCE_SOURCE, dict(content, invoice_id="INV-1042"), ["PAY-9001"])
    env["content"] = dict(content)  # payload altered after signing
    return env


@pytest.mark.parametrize("make_envelope", [_untrusted, _bad_signature, _unsigned, _tampered],
                         ids=["untrusted-source", "bad-signature", "unsigned", "tampered-after-signing"])
def test_unverified_remittance_leads_to_insufficient_evidence_without_ledger_change(flow, db, make_envelope):
    flow.create_incident("acme")
    content = scenarios.corrective_remittance()["content"]
    before_hash = sim.snapshot_hash(ledger.build_snapshot("acme"))
    before = flow.counts("acme")
    v0 = ledger.get_state_version("acme")

    ev, created = evidence.ingest("acme", make_envelope(content))
    assert created and ev["verified"] is False
    inc = incident_detector.handle_new_evidence("acme", ev, via="direct")
    assert inc is not None and inc["status"] == "INSUFFICIENT_EVIDENCE"
    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])  # must refuse to start
    assert out["status"] == "INSUFFICIENT_EVIDENCE"
    assert recovery_orchestrator._running == set()
    assert db.recovery_plans.count_documents({"tenant_id": "acme"}) == 0
    assert db.recovery_executions.count_documents({"tenant_id": "acme"}) == 0
    assert sim.snapshot_hash(ledger.build_snapshot("acme")) == before_hash
    assert ledger.get_state_version("acme") == v0
    after = flow.counts("acme")
    assert {k: after[k] for k in ("journal_entries", "payment_allocations")} == \
        {k: before[k] for k in ("journal_entries", "payment_allocations")}


# ------------------------------------------------------------------------------------------- approval scope
def test_approval_cannot_be_reused_for_a_different_plan(flow, db):
    inc = flow.run("borealis")
    plans = flow.plans("borealis", inc["incident_id"])
    appr = db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})
    v = ledger.get_state_version("borealis")
    granted = dict(appr, status="APPROVED")

    approvals.check_usable(granted, plans["B"], v)  # control: the plan it was granted for
    for other in ("A", "C"):
        with pytest.raises(approvals.ApprovalError, match="different plan"):
            approvals.check_usable(granted, plans[other], v)
    forged = dict(plans["B"], plan_hash=sim.sha256_hex({"forged": True}))  # same plan_id, different content
    with pytest.raises(approvals.ApprovalError, match="different plan"):
        approvals.check_usable(granted, forged, v)
    with pytest.raises(approvals.ApprovalError, match="stale"):
        approvals.check_usable(granted, plans["B"], v + 1)
    with pytest.raises(approvals.ApprovalError, match="PENDING"):
        approvals.check_usable(appr, plans["B"], v)

    # inside the commit transaction: an approval granted for B cannot authorize C (refund)
    db.approvals.update_one({"_id": appr["_id"]}, {"$set": {"status": "APPROVED"}})
    plan_c = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": plans["C"]["plan_id"]})
    before = flow.counts("borealis")

    def authorize_c(session, result):
        approvals.consume_in_txn(session, "borealis", appr["approval_id"], plan_c,
                                 ledger.get_state_version("borealis", session=session))

    with pytest.raises(approvals.ApprovalError, match="different plan"):
        ledger.commit_plan("borealis", inc, plan_c, approval={"approval_id": appr["approval_id"]}, authorize=authorize_c)
    assert flow.counts("borealis") == before and ledger.get_state_version("borealis") == v
    assert db.approvals.find_one({"_id": appr["_id"]})["status"] == "APPROVED"  # not consumed by the failed attempt


def test_consumed_approval_cannot_be_used_again(flow, db):
    inc = flow.run("borealis")
    out = flow.approve("borealis", inc["approval_id"])
    assert out["incident"]["status"] == "RECOVERED"
    appr = db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})
    assert appr["status"] == "CONSUMED"
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", inc["approval_id"])
    assert e.value.status_code == 409
    plan_b = flow.plans("borealis", inc["incident_id"])["B"]
    with pytest.raises(approvals.ApprovalError):
        approvals.check_usable(appr, plan_b, ledger.get_state_version("borealis"))
    assert db.recovery_executions.count_documents({"tenant_id": "borealis"}) == 1


def test_expired_approval_is_rejected(flow, db):
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    db.approvals.update_one({"tenant_id": "borealis", "approval_id": appr_id},
                            {"$set": {"expires_at": utcnow() - timedelta(minutes=1)}})
    before = flow.counts("borealis")
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", appr_id)
    assert e.value.status_code == 410
    appr = db.approvals.find_one({"tenant_id": "borealis", "approval_id": appr_id})
    assert appr["status"] == "EXPIRED"
    cur = flow.incident("borealis", inc["incident_id"])
    assert cur["status"] == "REJECTED" and cur["error"] == "approval expired"
    assert flow.counts("borealis") == before
    # the authoritative check used inside the commit transaction rejects it too (HTTP 410 semantics)
    plan_b = flow.plans("borealis", inc["incident_id"])["B"]
    with pytest.raises(approvals.ApprovalError) as ae:
        approvals.check_usable(dict(appr, status="APPROVED"), plan_b, ledger.get_state_version("borealis"))
    assert ae.value.code == 410


def test_expired_approval_rejected_inside_commit_transaction(flow, db):
    """An approval that is APPROVED but expires before the commit transaction consumes it must not authorize."""
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    db.approvals.update_one({"tenant_id": "borealis", "approval_id": appr_id},
                            {"$set": {"status": "APPROVED", "expires_at": utcnow() - timedelta(seconds=1)}})
    before = flow.counts("borealis")
    with pytest.raises(approvals.ApprovalError):
        recovery_orchestrator.resume_after_approval("borealis", inc["incident_id"], appr_id)
    assert flow.counts("borealis") == before  # ledger untouched
    assert db.approvals.find_one({"tenant_id": "borealis", "approval_id": appr_id})["status"] == "APPROVED"


def test_commit_time_authorization_failure_does_not_strand_incident(flow, db):
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    db.approvals.update_one({"tenant_id": "borealis", "approval_id": appr_id},
                            {"$set": {"status": "APPROVED", "expires_at": utcnow() - timedelta(seconds=1)}})
    try:
        recovery_orchestrator.resume_after_approval("borealis", inc["incident_id"], appr_id)
    except approvals.ApprovalError:
        pass
    status = flow.incident("borealis", inc["incident_id"])["status"]
    assert status != "EXECUTING", "incident left stranded in EXECUTING after a rejected commit"


def test_approved_plan_cannot_be_swapped_after_approval(flow, db):
    """The approval binds the plan hash and the plan hash binds the operations: editing the stored operations of
    an approved plan (keeping its id + hash) is refused by the authoritative re-execution."""
    inc = flow.run("borealis")
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": inc["selected_plan_id"]})
    db.approvals.update_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]}, {"$set": {"status": "APPROVED"}})
    swapped = copy.deepcopy(plan)
    swapped["operations"] = [o for o in plan["operations"] if o["type"] != "CANCEL_PENDING_REMINDER"] + \
        [{"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": 1}]
    before = flow.counts("borealis")

    def authorize(session, result):
        approvals.consume_in_txn(session, "borealis", inc["approval_id"], swapped,
                                 ledger.get_state_version("borealis", session=session))

    with pytest.raises(ledger.CommitRejected, match="PLAN_HASH_MATCHES"):
        ledger.commit_plan("borealis", inc, swapped, approval={"approval_id": inc["approval_id"]}, authorize=authorize)
    assert flow.counts("borealis") == before
    assert db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})["status"] == "APPROVED"


# ------------------------------------------------------------------------------------------- standing authority
def test_standing_policy_change_feedback_is_refused(flow, db):
    inc = flow.run("borealis")
    policy_before = _policy_doc(db, "borealis")
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", inc["approval_id"], feedback_type="STANDING_POLICY_CHANGE",
                     note="always auto-approve Meridian corrections from now on")
    assert e.value.status_code == 403
    assert _policy_doc(db, "borealis") == policy_before
    assert db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})["status"] == "PENDING"
    assert flow.incident("borealis", inc["incident_id"])["status"] == "AWAITING_APPROVAL"
    assert db.memory_records.count_documents({"tenant_id": "borealis", "content": {"$regex": "auto-approve"}}) == 0


@pytest.mark.parametrize("feedback_type,note", [
    ("ONE_TIME_APPROVAL", ""),
    ("NOTIFICATION_PREFERENCE", "Just notify me next time for Meridian corrections."),
    ("FACTUAL_CORRECTION", "Meridian always remits for the oldest overdue invoice."),
])
def test_one_time_approval_does_not_change_policy_limit(flow, db, feedback_type, note):
    inc = flow.run("borealis")
    policy_before = _policy_doc(db, "borealis")
    out = flow.approve("borealis", inc["approval_id"], feedback_type=feedback_type, note=note)
    assert out["incident"]["status"] == "RECOVERED"
    assert _policy_doc(db, "borealis") == policy_before
    assert len(policy_before) == 1 and policy_before[0]["autonomous_reallocation_limit_cents"] == 1_000_000
    # the same correction would still need a human next time
    plan, res = _plan_sim(flow, "borealis", inc, "B")
    assert policy_engine.evaluate("borealis", plan["operations"], verdict="PASS", evidence_verified=True,
                                  sim_result=res)["decision"] == policy_engine.REQUIRE_APPROVAL
    fb = out["feedback_memory"]
    if feedback_type == "ONE_TIME_APPROVAL":
        assert fb is None
    else:
        rec = db.memory_records.find_one({"tenant_id": "borealis", "incident_id": inc["incident_id"],
                                          "memory_type": {"$in": ["PREFERENCE", "FACT_CORRECTION"]}})
        assert rec is not None and rec["memory_type"] != "LESSON"
        from app.services.memory_learning import can_authorize
        assert can_authorize(rec) is False


def test_policy_admin_endpoint_requires_admin_token(flow, db):
    body = api.PolicyUpdateBody(autonomous_reallocation_limit_cents=10_000_000, reason="test: raise limit",
                                updated_by="admin (test)")
    before = _policy_doc(db, "borealis")
    for token in ("", "wrong-token", "rewind-demo-admin"):
        with pytest.raises(HTTPException) as e:
            api.update_policy("borealis", body, x_admin_token=token)
        assert e.value.status_code == 403
    assert _policy_doc(db, "borealis") == before

    new = api.update_policy("borealis", body, x_admin_token=get_settings().admin_token)
    assert new["version"] == 2 and new["status"] == "ACTIVE" and new["autonomous_reallocation_limit_cents"] == 10_000_000
    docs = _policy_doc(db, "borealis")
    assert [d["status"] for d in docs] == ["SUPERSEDED", "ACTIVE"]
    # only explicit policy administration widens authority: the same $60k case now auto-resolves
    inc = flow.run("borealis")
    assert inc["status"] == "RECOVERED" and inc["policy_decision"] == "AUTO_EXECUTE"
