"""Regression tests for the adversarial-review defects in the workflow layer.

Covers: #2 double allocation, #4 stranded incidents / approval races / expiry, #5 unique-match guardrail,
#8 permanent MEMORY_SYNC_PENDING, #9 _fail after commit, #10 event sequence visibility, #11 admin/demo
endpoint protection, #13 provider supersede honesty, and the deduplicated misallocation summary.
"""
from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.config import get_settings
from app.fixtures import scenarios
from app.fixtures.seed import issue_invoice
from app.integrations import providers
from app.integrations.base import ProviderError
from app.integrations.deterministic_reasoner import DeterministicReasoner
from app.integrations.local_providers import LocalMemoryProvider
from app.integrations.mongodb_adapter import get_db, run_transaction, utcnow
from app.models.reasoning import AllocationDecision
from app.routes import api
from app.services import agents, approvals, demo, events, ledger, recovery_orchestrator
from app.sim import rewind_sim as sim

PAY = "PAY-9001"
USD60K = 6_000_000


def _active_allocs(db, tenant="acme", payment_id=PAY):
    return list(db.payment_allocations.find({"tenant_id": tenant, "payment_id": payment_id, "status": "ACTIVE",
                                             "kind": "APPLICATION"}))


def _unapplied(tenant="acme", payment_id=PAY):
    lv = ledger.ledger_view(tenant)
    return sim.account_balances(lv["journal_entries"]).get(f"{sim.UNAPPLIED}:{payment_id}", 0)


# ------------------------------------------------------------------------------------------- #2 double allocation
def test_interleaved_second_allocation_is_rejected_inside_transaction(flow, db):
    """t_double_alloc.py: request B passed the demo guard before A committed, then decides + commits after A."""
    pay = scenarios.incident_payment()
    demo.create_incident("acme")
    assert agents.receive_payment("acme", pay)["payment_id"] == PAY  # idempotent: returns the existing payment
    d = agents.decide_allocation("acme", pay, mode="legacy", session_id="b")
    assert d["decision"] == "APPLY" and d["invoice_id"] == "INV-1047"  # INV-1042 is no longer open
    before = flow.counts("acme")
    sv = ledger.get_state_version("acme")
    with pytest.raises(ledger.CommitRejected, match="over-apply"):
        agents.commit_allocation_decision("acme", pay, d, agent_version="B")
    assert flow.counts("acme") == before and ledger.get_state_version("acme") == sv  # no write at all
    assert [a["invoice_id"] for a in _active_allocs(db)] == ["INV-1042"]
    assert _unapplied() == 0
    assert db.invoices.find_one({"tenant_id": "acme", "invoice_id": "INV-1047"})["outstanding_amount_cents"] == USD60K


def test_second_create_incident_is_refused(flow, db):
    demo.create_incident("acme")
    with pytest.raises(demo.DemoError, match="already exists"):
        demo.create_incident("acme")
    assert len(_active_allocs(db)) == 1


@pytest.mark.parametrize("offset", [0.0, 0.01, 0.03])
def test_concurrent_create_incident_allocates_payment_once(flow, db, offset):
    """t_double_alloc2.py: two concurrent create_incident calls."""
    results, errors = [], []

    def run():
        try:
            results.append(demo.create_incident("acme"))
        except demo.DemoError as e:
            errors.append(e)

    t1, t2 = threading.Thread(target=run), threading.Thread(target=run)
    t1.start()
    time.sleep(offset)
    t2.start()
    t1.join()
    t2.join()
    assert len(results) == 1 and len(errors) == 1, (results, errors)
    allocs = _active_allocs(db)
    assert len(allocs) == 1 and allocs[0]["amount_cents"] == USD60K
    assert _unapplied() == 0
    pay = next(p for p in ledger.ledger_view("acme")["payments"] if p["payment_id"] == PAY)
    assert (pay["allocated_cents"], pay["unapplied_cents"]) == (USD60K, 0)
    assert db.payments.count_documents({"tenant_id": "acme", "payment_id": PAY}) == 1


def test_happy_path_still_recovers_after_concurrent_create(flow, db):
    """t_happy_and_double.py: the books stay repairable after a concurrent double request."""
    threads = [threading.Thread(target=lambda: _swallow(demo.create_incident, "acme")) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ev, _ = flow.deliver_remittance("acme")
    from app.services import incident_detector

    inc, created = incident_detector.detect("acme", ev)
    assert created
    assert recovery_orchestrator.run_recovery("acme", inc["incident_id"])["status"] == "RECOVERED"
    assert [a["invoice_id"] for a in _active_allocs(db)] == ["INV-1047"]


def _swallow(fn, *a):
    try:
        fn(*a)
    except demo.DemoError:
        pass


# ------------------------------------------------------------------------------------------- #4 stranded incidents
def test_approval_expiring_mid_commit_moves_incident_to_failed(flow, db, monkeypatch):
    """t_stuck_exec.py: the approval expires between the route's expiry check and the commit transaction."""
    inc = flow.run("borealis")
    assert inc["status"] == "AWAITING_APPROVAL"
    appr_id = inc["approval_id"]
    before = flow.counts("borealis")
    real = approvals.utcnow
    monkeypatch.setattr(approvals, "utcnow", lambda: real() + timedelta(minutes=31))
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", appr_id)
    assert e.value.status_code == 410
    monkeypatch.setattr(approvals, "utcnow", real)
    cur = flow.incident("borealis", inc["incident_id"])
    assert cur["status"] == "FAILED" and "approval expired" in cur["error"]
    assert cur.get("execution") is None
    assert flow.counts("borealis") == before  # transaction rolled back: ledger untouched
    assert db.approvals.find_one({"approval_id": appr_id})["status"] == "APPROVED"  # consume rolled back
    assert db.recovery_plans.find_one({"plan_id": inc["selected_plan_id"]})["status"] == "COMMIT_REJECTED"
    # no route can drive it any further, and none returns a 500
    for call in (lambda: flow.approve("borealis", appr_id),
                 lambda: api.reject(appr_id, api.RejectBody(tenant_id="borealis"))):
        with pytest.raises(HTTPException) as e2:
            call()
        assert e2.value.status_code == 409
    assert flow.incident("borealis", inc["incident_id"])["status"] == "FAILED"


def test_commit_rejected_on_auto_path_does_not_strand(flow, db, monkeypatch):
    inc = flow.detect("acme")

    def boom(*a, **k):
        raise ledger.CommitRejected("simulated invariant failure inside the transaction")

    monkeypatch.setattr(recovery_orchestrator.ledger, "commit_plan", boom)
    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    assert out["status"] == "FAILED" and "CommitRejected" in out["error"]
    assert db.recovery_executions.count_documents({"tenant_id": "acme"}) == 0


def test_expired_pending_approval_moves_incident_out_of_awaiting(flow, db):
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    db.approvals.update_one({"approval_id": appr_id}, {"$set": {"expires_at": utcnow() - timedelta(minutes=1)}})
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", appr_id)
    assert e.value.status_code == 410
    cur = flow.incident("borealis", inc["incident_id"])
    assert cur["status"] == "REJECTED" and cur["error"] == "approval expired"
    assert db.approvals.find_one({"approval_id": appr_id})["status"] == "EXPIRED"
    assert db.recovery_executions.count_documents({"tenant_id": "borealis"}) == 0


def test_reject_cannot_overwrite_an_approved_approval(flow, db):
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    db.approvals.update_one({"approval_id": appr_id}, {"$set": {"status": "APPROVED"}})
    with pytest.raises(HTTPException) as e:
        api.reject(appr_id, api.RejectBody(tenant_id="borealis"))
    assert e.value.status_code == 409
    assert db.approvals.find_one({"approval_id": appr_id})["status"] == "APPROVED"
    assert flow.incident("borealis", inc["incident_id"])["status"] == "AWAITING_APPROVAL"


def test_approve_compare_and_set_detects_concurrent_decision(flow, db, monkeypatch):
    """The approval leaves PENDING between the route's read and its write: 409, nothing executed."""
    inc = flow.run("borealis")
    appr_id = inc["approval_id"]
    real_get = approvals.get

    def racing_get(tenant_id, approval_id):
        a = real_get(tenant_id, approval_id)
        db.approvals.update_one({"approval_id": approval_id}, {"$set": {"status": "REJECTED"}})  # concurrent reject
        return a

    monkeypatch.setattr(api.approvals, "get", racing_get)
    with pytest.raises(HTTPException) as e:
        flow.approve("borealis", appr_id)
    assert e.value.status_code == 409
    assert db.recovery_executions.count_documents({"tenant_id": "borealis"}) == 0
    assert flow.incident("borealis", inc["incident_id"])["status"] == "AWAITING_APPROVAL"


def test_borealis_approve_still_recovers(flow, db):
    inc = flow.run("borealis")
    out = flow.approve("borealis", inc["approval_id"])
    assert out["incident"]["status"] == "RECOVERED"
    assert out["approval"]["status"] == "CONSUMED"
    assert [a["invoice_id"] for a in _active_allocs(db, "borealis")] == ["INV-1047"]


# ------------------------------------------------------------------------------------------- #5 guardrail
class HeuristicFollowingLLM(DeterministicReasoner):
    name = "gemini"
    mode = "LIVE"

    def decide_allocation(self, ctx):
        return AllocationDecision(decision="APPLY", invoice_id="INV-1042", memory_ids_used=["MEM-acme-meridian-heuristic"],
                                  rationale="Customer history says enterprise payments correspond to INV-1042.")


def _meridian_payment(pid="PAY-7000", memo="Meridian payment", amount=1_000_000):
    return {"payment_id": pid, "customer_id": scenarios.MERIDIAN, "amount_cents": amount, "currency": "USD",
            "received_at": "2026-12-05T10:00:00Z", "original_memo": memo}


def test_unique_amount_match_must_be_the_chosen_invoice(flow, db):
    """t_guardrail.py: INV-3000 uniquely matches the amount but the model chose INV-1042."""
    providers.set_providers(reasoning_p=HeuristicFollowingLLM())
    issue_invoice("acme", {"invoice_id": "INV-3000", "customer_id": scenarios.MERIDIAN, "original_amount_cents": 1_000_000,
                           "issue_date": "2026-11-30", "due_date": "2026-12-30", "description": "x"})
    pay = _meridian_payment()
    agents.receive_payment("acme", pay)
    d = agents.decide_allocation("acme", pay, mode="guarded", session_id="s1")
    assert d["decision"] == "HOLD_UNAPPLIED" and d["invoice_id"] is None
    assert d["guardrail"] and "unique match" in d["guardrail"]


def test_memo_reference_requires_whole_invoice_id():
    f = agents.memo_references_invoice
    assert f("Payment for INV-1042, thanks", "INV-1042")
    assert f("inv-1042", "INV-1042")
    assert f("INV-1042/INV-1047", "INV-1047")
    assert not f("Payment for INV-10421", "INV-1042")
    assert not f("Payment for XINV-1042", "INV-1042")
    assert not f("Payment for INV-104", "INV-1042")
    assert not f("", "INV-1042") and not f("INV-1042", None)


def test_memo_substring_does_not_back_an_apply(flow, db):
    providers.set_providers(reasoning_p=HeuristicFollowingLLM())
    pay = _meridian_payment(pid="PAY-7001", memo="ref INV-10420", amount=1_234_500)
    agents.receive_payment("acme", pay)
    d = agents.decide_allocation("acme", pay, mode="guarded", session_id="s2")
    assert d["decision"] == "HOLD_UNAPPLIED" and d["guardrail"]


# ------------------------------------------------------------------------------------------- #8 / #9 memory sync
class FlakyMemory(LocalMemoryProvider):
    fail = True

    def remember_verified(self, tenant_id, memory):
        if self.fail and "lesson" in memory["memory_id"]:
            raise ProviderError("simulated outage")
        return super().remember_verified(tenant_id, memory)


def _acme_sync_pending(flow):
    fl = FlakyMemory()
    providers.set_providers(memory_p=fl)
    inc = flow.run("acme")
    assert inc["status"] == "MEMORY_SYNC_PENDING", inc.get("error")
    return fl, inc


def test_memory_sync_pending_is_not_permanent_after_crash(flow, db):
    """t_memsync.py: outbox already DONE but the incident is still MEMORY_SYNC_PENDING."""
    fl, inc = _acme_sync_pending(flow)
    fl.fail = False
    assert [o["status"] for o in recovery_orchestrator.retry_memory_sync("acme")] == ["RECOVERED"]
    assert recovery_orchestrator.retry_memory_sync("acme") == []
    db.incidents.update_one({"incident_id": inc["incident_id"]}, {"$set": {"status": "MEMORY_SYNC_PENDING"}})
    assert [o["status"] for o in recovery_orchestrator.retry_memory_sync("acme")] == ["RECOVERED"]
    assert db.memory_records.count_documents({"tenant_id": "acme", "memory_type": "LESSON"}) == 1


def test_memory_sync_stays_pending_while_provider_is_down(flow, db):
    _, inc = _acme_sync_pending(flow)
    assert [o["status"] for o in recovery_orchestrator.retry_memory_sync("acme")] == ["MEMORY_SYNC_PENDING"]


def test_fail_after_commit_parks_in_memory_sync_pending(flow, db):
    fl, inc = _acme_sync_pending(flow)
    db.incidents.update_one({"incident_id": inc["incident_id"]}, {"$set": {"status": "MEMORY_UPDATING"}})
    recovery_orchestrator._fail("acme", inc["incident_id"], "FAILED", "RuntimeError: post-commit bookkeeping")
    cur = flow.incident("acme", inc["incident_id"])
    assert cur["status"] == "MEMORY_SYNC_PENDING"  # the ledger repair is committed: never FAILED
    fl.fail = False
    assert [o["status"] for o in recovery_orchestrator.retry_memory_sync("acme")] == ["RECOVERED"]


def test_fail_without_commit_still_fails(flow, db):
    inc = flow.detect("acme")
    recovery_orchestrator._fail("acme", inc["incident_id"], "FAILED", "RuntimeError: x")
    assert flow.incident("acme", inc["incident_id"])["status"] == "FAILED"
    # terminal states are never overwritten
    recovery_orchestrator._fail("acme", inc["incident_id"], "STALE_STATE", "late")
    assert flow.incident("acme", inc["incident_id"])["status"] == "FAILED"


# ------------------------------------------------------------------------------------------- #13 supersede honesty
class SupersedeFails(LocalMemoryProvider):
    def supersede_memory(self, tenant_id, memory_id, replacement):
        raise ProviderError("supersede endpoint unavailable")


def test_provider_supersede_failure_is_not_reported_as_synced(flow, db):
    providers.set_providers(memory_p=SupersedeFails())
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED"
    mu = inc["memory_update"]
    assert mu["status"] == "SYNCED_PARTIAL"
    assert mu["provider_supersede"]["status"] == "FAILED" and "supersede endpoint unavailable" in mu["provider_supersede"]["errors"][0]
    assert mu["last_error"]
    # the authoritative registry still superseded the heuristic
    heur = db.memory_records.find_one({"tenant_id": "acme", "memory_id": "MEM-acme-meridian-heuristic"})
    assert heur["status"] == "SUPERSEDED"


def test_clean_sync_reports_synced(flow, db):
    inc = flow.run("acme")
    assert inc["memory_update"]["status"] == "SYNCED"
    assert inc["memory_update"]["provider_supersede"]["status"] == "DONE"


# ------------------------------------------------------------------------------------------- ledger summary
def test_misallocation_summary_dedupes_by_payment_and_skips_terminal(flow, db):
    inc = flow.detect("acme")
    assert ledger.ledger_view("acme")["summary"]["misallocated_cents"] == USD60K
    doc = db.incidents.find_one({"incident_id": inc["incident_id"]}, {"_id": 0})
    db.incidents.insert_one({**doc, "incident_id": inc["incident_id"] + "-dup", "detection_key": "dup"})
    db.incidents.insert_one({**doc, "incident_id": inc["incident_id"] + "-ie", "detection_key": "ie",
                             "status": "INSUFFICIENT_EVIDENCE"})
    s = ledger.ledger_view("acme")["summary"]
    assert s["misallocated_cents"] == USD60K
    assert s["incidents_open"] == 2


# ------------------------------------------------------------------------------------------- #10 events
def test_event_seq_is_not_visible_out_of_order(flow, db):
    """A non-transactional emit cannot become visible with seq N+1 while seq N is still uncommitted."""
    other: dict = {}
    started = threading.Event()

    def concurrent_emit():
        started.set()
        other.update(events.emit("acme", "concurrent event", type="test"))

    def txn(session):
        mine = events.emit("acme", "transactional event", type="test", session=session)
        t = threading.Thread(target=concurrent_emit)
        t.start()
        started.wait()
        time.sleep(0.3)
        # the concurrent emit must not be visible yet with a higher seq
        assert get_db().workflow_events.count_documents({"tenant_id": "acme", "seq": {"$gt": mine["seq"]}}) == 0
        return mine, t

    mine, t = run_transaction(txn)
    t.join(10)
    assert other and other["seq"] > mine["seq"]
    seqs = [e["seq"] for e in events.list_events("acme", after_seq=mine["seq"] - 1)]
    assert mine["seq"] in seqs and other["seq"] in seqs


def test_concurrent_emits_have_unique_increasing_seqs(flow, db):
    def burst():
        for i in range(10):
            events.emit("acme", f"burst {i}", type="test")

    ts = [threading.Thread(target=burst) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    seqs = [e["seq"] for e in events.list_events("acme") if e["type"] == "test"]
    assert len(seqs) == 40 and len(set(seqs)) == 40 and seqs == sorted(seqs)


# ------------------------------------------------------------------------------------------- #11 endpoint protection
def test_demo_reset_refused_outside_demo_mode(flow, db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "demo_mode", False)
    with pytest.raises(HTTPException) as e:
        api.demo_reset(api.ResetBody(tenant_id="acme"))
    assert e.value.status_code == 403
    monkeypatch.setattr(s, "demo_mode", True)
    assert api.demo_reset(api.ResetBody(tenant_id="acme"))["ok"] is True


def test_market_context_refresh_requires_admin_token(flow, db):
    with pytest.raises(HTTPException) as e:
        api.market_context_refresh(x_admin_token="")
    assert e.value.status_code == 403
    with pytest.raises(HTTPException):
        api.market_context_refresh(x_admin_token="wrong")
    out = api.market_context_refresh(x_admin_token=get_settings().admin_token)
    assert isinstance(out, dict)


def test_acme_happy_path_still_auto_recovers(flow, db):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED" and inc["execution"]["approval_id"] is None
    plans = flow.plans("acme", inc["incident_id"])
    assert plans["A"]["verdict"] == "FAIL"
    assert plans["B"]["status"] == "EXECUTED"
    assert plans["C"]["requires_approval"] is True
    assert ledger.ledger_view("acme")["summary"]["misallocated_cents"] == 0


def test_learning_test_still_scores(flow, db):
    flow.run("acme")
    run = demo.run_learning_test("acme")
    assert run["summary"]["rewind_correct"] == 2 and run["summary"]["baseline_correct"] == 0
