"""Regression tests for the adversarial-review fixes in the financial core.

#1  incomplete / over-scoped plans must not pass hard invariants (VERIFIED_ALLOCATION_APPLIED,
    REMINDER_CANCELLATION_JUSTIFIED, PLAN_SCOPE)
#3  remittance amount / customer / currency must match the payment before autonomous action
#6  pre-existing unrelated stale reminders must not fail every plan
#7  a REVIEW verdict or external cash movement always requires approval, whatever the policy flags say
#12 overdue partially paid invoices report OVERDUE
"""
from __future__ import annotations

import pytest

from app.fixtures import scenarios
from app.fixtures.seed import issue_invoice, publish_remittance
from app.services import agents, incident_detector, ledger, policy_engine, recovery_orchestrator
from app.sim import rewind_sim as sim

from .conftest import MERIDIAN

USD60K = 6_000_000
INC = "INC-acme-0001"


def _ctx(flow, **extra) -> dict:
    """Snapshot context as the orchestrator now builds it (incl. verified amount + customer)."""
    ctx = {"incident_id": INC, "payment_id": "PAY-9001", "verified_invoice_id": "INV-1047", "evidence_ids": [],
           "verified_amount_cents": USD60K, "customer_id": MERIDIAN}
    m = flow.market_context()
    if m:
        ctx["market"] = m
    ctx.update(extra)
    return ctx


def _simulate(snap: dict, ops: list[dict]) -> dict:
    ph = sim.plan_hash(snap["tenant_id"], INC, sim.snapshot_hash(snap), ops)
    return sim.simulate(snap, {"incident_id": INC, "operations": ops, "plan_hash": ph})


def _failed(res: dict) -> set[str]:
    return {r["code"] for r in res["validation_results"] if not r["passed"] and r["severity"] == "HARD"}


def _plans(alloc: str, col: str) -> dict[str, list[dict]]:
    return {
        "full": [{"type": "REVERSE_ALLOCATION", "allocation_id": alloc},
                 {"type": "APPLY_PAYMENT", "payment_id": "PAY-9001", "invoice_id": "INV-1047", "amount_cents": USD60K},
                 {"type": "CANCEL_PENDING_REMINDER", "collection_action_id": col},
                 {"type": "RECALCULATE_FORECAST"}],
        "reverse_only": [{"type": "REVERSE_ALLOCATION", "allocation_id": alloc}, {"type": "RECALCULATE_FORECAST"}],
        "one_cent": [{"type": "REVERSE_ALLOCATION", "allocation_id": alloc},
                     {"type": "APPLY_PAYMENT", "payment_id": "PAY-9001", "invoice_id": "INV-1047", "amount_cents": 1},
                     {"type": "RECALCULATE_FORECAST"}],
        "refund_full": [{"type": "REVERSE_ALLOCATION", "allocation_id": alloc},
                        {"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": USD60K},
                        {"type": "REQUEST_APPROVAL", "reason": "External refund requires human approval"},
                        {"type": "RECALCULATE_FORECAST"}],
        "refund_partial": [{"type": "REVERSE_ALLOCATION", "allocation_id": alloc},
                           {"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": 1},
                           {"type": "RECALCULATE_FORECAST"}],
    }


# ------------------------------------------------------------------------------------------------ #1
def test_incomplete_plans_fail_verified_allocation_invariant(flow):
    """t_sim_partial.py: reverse-only and 1-cent plans used to PASS and be auto-executed."""
    r = flow.create_incident("acme")
    snap = flow.snapshot("acme", _ctx(flow))
    plans = _plans(r["allocation_id"], r["collection_actions"][0])

    full = _simulate(snap, plans["full"])
    assert full["verdict"] == "PASS", _failed(full)
    assert policy_engine.evaluate("acme", plans["full"], verdict="PASS", evidence_verified=True,
                                  sim_result=full)["decision"] == policy_engine.AUTO_EXECUTE

    for name in ("reverse_only", "one_cent"):
        res = _simulate(snap, plans[name])
        assert res["verdict"] == "FAIL", name
        assert "VERIFIED_ALLOCATION_APPLIED" in _failed(res), (name, _failed(res))
        pol = policy_engine.evaluate("acme", plans[name], verdict=res["verdict"], evidence_verified=True, sim_result=res)
        assert pol["decision"] == policy_engine.DENY

    # refund path: full refund of the freed cash stays REVIEW (approval), partial refund is a hard failure
    refund = _simulate(snap, plans["refund_full"])
    assert refund["verdict"] == "REVIEW" and not _failed(refund)
    partial = _simulate(snap, plans["refund_partial"])
    assert partial["verdict"] == "FAIL" and "VERIFIED_ALLOCATION_APPLIED" in _failed(partial)


def test_pure_snapshot_without_incident_context_is_unchanged(flow):
    """New incident-scoped invariants only apply when the orchestrator supplies the incident context."""
    r = flow.create_incident("acme")
    snap = flow.snapshot("acme")
    res = _simulate(snap, _plans(r["allocation_id"], r["collection_actions"][0])["reverse_only"])
    codes = {v["code"] for v in res["validation_results"]}
    assert not codes & {"VERIFIED_ALLOCATION_APPLIED", "REMINDER_CANCELLATION_JUSTIFIED", "PLAN_SCOPE"}
    assert res["verdict"] == "PASS"


def test_unrelated_reminder_cancellation_is_out_of_scope(flow):
    """t_scope.py: cancelling the reminder of an unrelated, still-unpaid invoice used to PASS / AUTO_EXECUTE."""
    issue_invoice("acme", {"invoice_id": "INV-1050", "customer_id": MERIDIAN, "original_amount_cents": 2_500_000,
                           "issue_date": "2026-10-01", "due_date": "2026-11-01", "description": "genuinely overdue"})
    ledger.bump_state_version("acme")
    r = flow.create_incident("acme")
    assert "COL-INV-1050-01" in r["collection_actions"]
    snap = flow.snapshot("acme", _ctx(flow))
    ops = _plans(r["allocation_id"], "COL-INV-1047-01")["full"]
    ops = ops[:3] + [{"type": "CANCEL_PENDING_REMINDER", "collection_action_id": "COL-INV-1050-01"}] + ops[3:]
    res = _simulate(snap, ops)
    assert res["verdict"] == "FAIL"
    assert {"REMINDER_CANCELLATION_JUSTIFIED", "PLAN_SCOPE"} <= _failed(res)
    pol = policy_engine.evaluate("acme", ops, verdict=res["verdict"], evidence_verified=True, sim_result=res)
    assert pol["decision"] == policy_engine.DENY


def test_cancelling_reminder_on_unpaid_verified_invoice_fails(flow):
    r = flow.create_incident("acme")
    snap = flow.snapshot("acme", _ctx(flow))
    ops = [{"type": "REVERSE_ALLOCATION", "allocation_id": r["allocation_id"]},
           {"type": "CANCEL_PENDING_REMINDER", "collection_action_id": "COL-INV-1047-01"},
           {"type": "RECALCULATE_FORECAST"}]
    res = _simulate(snap, ops)
    assert {"REMINDER_CANCELLATION_JUSTIFIED", "VERIFIED_ALLOCATION_APPLIED"} <= _failed(res)


def _second_payment(tenant="acme"):
    """PAY-8000 → INV-1050 via the guarded agent (an unrelated, correct allocation)."""
    issue_invoice(tenant, {"invoice_id": "INV-1050", "customer_id": MERIDIAN, "original_amount_cents": 2_500_000,
                           "issue_date": "2026-10-01", "due_date": "2026-11-01", "description": "overdue"})
    ledger.bump_state_version(tenant)
    agents.run_collections_agent(tenant)
    pay = {"payment_id": "PAY-8000", "customer_id": MERIDIAN, "amount_cents": 2_500_000, "currency": "USD",
           "received_at": "2026-12-05T08:00:00Z", "original_memo": "Payment for INV-1050"}
    agents.receive_payment(tenant, pay)
    d = agents.decide_allocation(tenant, pay, mode="guarded", session_id="g")
    agents.commit_allocation_decision(tenant, pay, d, "v1")
    assert d["decision"] == "APPLY" and d["invoice_id"] == "INV-1050"
    return pay


def test_reversing_or_refunding_unrelated_payment_is_out_of_scope(flow, db):
    _second_payment()
    r = flow.create_incident("acme")
    other = db.payment_allocations.find_one({"tenant_id": "acme", "payment_id": "PAY-8000", "status": "ACTIVE"})
    snap = flow.snapshot("acme", _ctx(flow))
    base = _plans(r["allocation_id"], "COL-INV-1047-01")["full"]

    res = _simulate(snap, base[:-1] + [{"type": "REVERSE_ALLOCATION", "allocation_id": other["allocation_id"]}, base[-1]])
    assert "PLAN_SCOPE" in _failed(res) and res["verdict"] == "FAIL"

    res = _simulate(snap, base[:-1] + [{"type": "PROPOSE_REFUND", "payment_id": "PAY-8000", "amount_cents": 100}, base[-1]])
    assert "PLAN_SCOPE" in _failed(res) and res["verdict"] == "FAIL"

    # a different customer bound to the incident is out of scope too
    res = _simulate(flow.snapshot("acme", _ctx(flow, customer_id="CUST-OTHER")), base)
    assert "PLAN_SCOPE" in _failed(res)


# ------------------------------------------------------------------------------------------------ #6
def test_preexisting_unrelated_stale_reminder_does_not_fail_recovery(flow, db):
    """t_preexisting.py: a stale reminder on an unrelated paid invoice used to fail every plan → FAILED."""
    _second_payment()
    assert db.collection_actions.find_one({"tenant_id": "acme", "collection_action_id": "COL-INV-1050-01"})["status"] == "PENDING"
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED", inc.get("error")
    plans = flow.plans("acme", inc["incident_id"])
    assert plans["A"]["verdict"] == "FAIL"
    assert plans["B"]["verdict"] == "PASS" and plans["B"]["failed_checks"] == []
    assert plans["C"]["verdict"] == "REVIEW"
    dep = next(v for v in plans["B"]["validation_results"] if v["code"] == "DEPENDENT_COLLECTIONS_CORRECTED")
    assert dep["passed"] and "COL-INV-1050-01" in dep["detail"]


def test_new_stale_reminder_still_fails(flow):
    """The plan's own stale reminder (verified invoice paid, reminder left PENDING) is still a hard failure."""
    r = flow.create_incident("acme")
    snap = flow.snapshot("acme", _ctx(flow))
    ops = [o for o in _plans(r["allocation_id"], "x")["full"] if o["type"] != "CANCEL_PENDING_REMINDER"]
    res = _simulate(snap, ops)
    assert "DEPENDENT_COLLECTIONS_CORRECTED" in _failed(res)


# ------------------------------------------------------------------------------------------------ #3
@pytest.mark.parametrize("override,needle", [
    ({"amount_cents": 100}, "amount"),
    ({"customer_id": "CUST-SOMEONE-ELSE"}, "customer"),
    ({"currency": "EUR"}, "currency"),
], ids=["amount", "customer", "currency"])
def test_inconsistent_verified_remittance_is_insufficient_evidence(flow, db, override, needle):
    """t_evidence_amount.py: a signed remittance for $1.00 used to auto-move the full $60,000."""
    flow.create_incident("acme")
    h0 = sim.snapshot_hash(ledger.build_snapshot("acme"))
    r = scenarios.corrective_remittance()
    ev, _ = publish_remittance("acme", dict(r["content"], **override), r["related_entity_ids"])
    assert ev["verified"] is True
    inc = incident_detector.handle_new_evidence("acme", ev, via="direct")
    assert inc["status"] == "INSUFFICIENT_EVIDENCE"
    assert inc["evidence_mismatch"] and any(needle in m for m in inc["evidence_mismatch"])
    assert inc["verified_amount_cents"] is None
    assert recovery_orchestrator.run_recovery("acme", inc["incident_id"])["status"] == "INSUFFICIENT_EVIDENCE"
    assert db.recovery_executions.count_documents({"tenant_id": "acme"}) == 0
    assert sim.snapshot_hash(ledger.build_snapshot("acme")) == h0


def test_consistent_remittance_stores_verified_amount(flow):
    inc = flow.detect("acme")
    assert inc["verified_amount_cents"] == USD60K and not inc["evidence_mismatch"]
    stored = flow.incident("acme", inc["incident_id"])
    assert stored["verified_amount_cents"] == USD60K


def test_evidence_mismatch_accepts_full_payment_amount():
    pay = {"customer_id": MERIDIAN, "currency": "USD", "amount_cents": 1000}
    alloc = {"amount_cents": 600}
    base = {"customer_id": MERIDIAN, "currency": "USD"}
    assert incident_detector.evidence_mismatch(dict(base, amount_cents=600), pay, alloc) == []
    assert incident_detector.evidence_mismatch(dict(base, amount_cents=1000), pay, alloc) == []
    assert incident_detector.evidence_mismatch(dict(base, amount_cents=700), pay, alloc)
    assert incident_detector.evidence_mismatch(dict(base, amount_cents=True), pay, alloc)


# ------------------------------------------------------------------------------------------------ #7
def test_refund_requires_approval_even_if_policy_flag_disabled(flow, db):
    """t_refund_policy.py: refunds_require_approval=False used to give AUTO_EXECUTE on a REVIEW verdict."""
    r = flow.create_incident("acme")
    db.policies.update_one({"tenant_id": "acme", "status": "ACTIVE"}, {"$set": {"refunds_require_approval": False}})
    snap = flow.snapshot("acme", _ctx(flow))
    ops = [{"type": "REVERSE_ALLOCATION", "allocation_id": r["allocation_id"]},
           {"type": "PROPOSE_REFUND", "payment_id": "PAY-9001", "amount_cents": USD60K},
           {"type": "RECALCULATE_FORECAST"}]
    res = _simulate(snap, ops)
    assert res["verdict"] == "REVIEW"
    pol = policy_engine.evaluate("acme", ops, verdict=res["verdict"], evidence_verified=True, sim_result=res)
    assert pol["decision"] == policy_engine.REQUIRE_APPROVAL


def test_review_verdict_always_escalates(flow):
    flow.create_incident("acme")
    ops = [{"type": "RECALCULATE_FORECAST"}]
    assert policy_engine.evaluate("acme", ops, verdict="PASS", evidence_verified=True)["decision"] == policy_engine.AUTO_EXECUTE
    assert policy_engine.evaluate("acme", ops, verdict="REVIEW", evidence_verified=True)["decision"] == policy_engine.REQUIRE_APPROVAL
    assert policy_engine.evaluate("acme", ops, verdict="FAIL", evidence_verified=True)["decision"] == policy_engine.DENY
    ext = {"diff": {"external_cash_movement_cents": 5}}
    assert policy_engine.evaluate("acme", ops, verdict="PASS", evidence_verified=True,
                                  sim_result=ext)["decision"] == policy_engine.REQUIRE_APPROVAL


# ------------------------------------------------------------------------------------------------ #12
def test_overdue_partially_paid_invoice_is_overdue():
    inv = {"original_amount_cents": 1000, "outstanding_amount_cents": 400, "due_date": "2026-11-01"}
    assert sim.invoice_status(inv, "2026-12-05") == "OVERDUE"
    assert sim.invoice_status(dict(inv, due_date="2026-12-31"), "2026-12-05") == "PARTIALLY_PAID"
    assert sim.invoice_status(dict(inv, outstanding_amount_cents=0), "2026-12-05") == "PAID"
    assert sim.invoice_status(dict(inv, outstanding_amount_cents=1000, due_date="2026-12-31"), "2026-12-05") == "OPEN"


# ------------------------------------------------------------------------------------------------ demo paths
def test_demo_paths_still_work(flow):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED"
    plans = flow.plans("acme", inc["incident_id"])
    assert (plans["A"]["verdict"], plans["B"]["verdict"], plans["C"]["verdict"]) == ("FAIL", "PASS", "REVIEW")
    assert plans["C"]["policy_decision"] == policy_engine.REQUIRE_APPROVAL
    codes = {v["code"] for v in plans["B"]["validation_results"]}
    assert {"VERIFIED_ALLOCATION_APPLIED", "REMINDER_CANCELLATION_JUSTIFIED", "PLAN_SCOPE"} <= codes
    bor = flow.run("borealis")
    assert bor["status"] == "AWAITING_APPROVAL"
    flow.approve("borealis", bor["approval_id"])
    assert flow.wait_for("borealis", bor["incident_id"], statuses={"RECOVERED"})["status"] == "RECOVERED"
