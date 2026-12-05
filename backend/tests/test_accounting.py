"""Accounting correctness: receipts, applications, compensating reversals, invariants, idempotency.

All money is integer cents.  The scenario: PAY-9001 ($60,000) was wrongly applied to INV-1042 by the legacy
accounting agent (outdated customer heuristic); verified remittance says it belongs to INV-1047.
"""
from __future__ import annotations

import copy
import threading

import pytest

from app.fixtures import scenarios
from app.services import agents, demo, evidence, incident_detector, ledger, recovery_orchestrator
from app.sim import rewind_sim as sim

pytestmark = pytest.mark.usefixtures("fresh_tenants")

USD60K = 6_000_000
PAY = scenarios.incident_payment()
MERIDIAN = scenarios.MERIDIAN


def _jes(db, tenant):
    return {j["journal_entry_id"]: j for j in db.journal_entries.find({"tenant_id": tenant})}


def _balances(db, tenant):
    return sim.account_balances(list(db.journal_entries.find({"tenant_id": tenant})))


def _hard_failures(res):
    return [r["code"] for r in res["validation_results"] if r["severity"] == "HARD" and not r["passed"]]


def _check(res, code):
    return next(r for r in res["validation_results"] if r["code"] == code)




# ------------------------------------------------------------------------------------------- receipt / application
def test_payment_receipt_posts_debit_cash_credit_unapplied(flow, db):
    v0 = ledger.get_state_version("acme")
    agents.receive_payment("acme", PAY)

    je = db.journal_entries.find_one({"tenant_id": "acme", "entry_type": "PAYMENT_RECEIPT"})
    assert je["journal_entry_id"] == "JE-PAY-9001-RECEIPT"
    assert je["debit_lines"] == [{"account": "CASH", "amount_cents": USD60K}]
    assert je["credit_lines"] == [{"account": "UNAPPLIED_CASH:PAY-9001", "amount_cents": USD60K}]
    assert je["reference_payment_id"] == "PAY-9001" and je["reference_invoice_id"] is None
    # receipt is separate from application: no allocation, invoices untouched
    assert db.payment_allocations.count_documents({"tenant_id": "acme"}) == 0
    lv = ledger.ledger_view("acme")
    pay = next(p for p in lv["payments"] if p["payment_id"] == "PAY-9001")
    assert (pay["allocated_cents"], pay["unapplied_cents"], pay["status"]) == (0, USD60K, "UNAPPLIED")
    assert lv["summary"]["cash_received_cents"] == USD60K
    assert lv["summary"]["unapplied_cash_cents"] == USD60K
    assert lv["summary"]["outstanding_receivables_cents"] == 2 * USD60K == lv["summary"]["ar_ledger_cents"]
    assert ledger.get_state_version("acme") == v0 + 1
    # the bank memo is recorded as evidence, but it is never verified proof of intent
    memo = db.evidence.find_one({"tenant_id": "acme", "evidence_id": db.payments.find_one({"payment_id": "PAY-9001"})["evidence_ids"][0]})
    assert memo["source_type"] == "PAYMENT_MEMO" and memo["verified"] is False
    # redelivery of the same bank-feed payment is idempotent
    agents.receive_payment("acme", PAY)
    assert db.journal_entries.count_documents({"tenant_id": "acme", "entry_type": "PAYMENT_RECEIPT"}) == 1
    assert ledger.get_state_version("acme") == v0 + 1
    # every accounting invariant holds on the resulting ledger
    res = sim.simulate(ledger.build_snapshot("acme", flow.context()), {"operations": []})
    assert res["verdict"] == "PASS" and _hard_failures(res) == []


def test_payment_application_posts_debit_unapplied_credit_ar(flow, db):
    out = demo.create_incident("acme")
    assert out["decision"] == "APPLY" and out["invoice_id"] == "INV-1042"
    alloc = db.payment_allocations.find_one({"tenant_id": "acme", "allocation_id": "ALLOC-PAY-9001-01"})
    assert {k: alloc[k] for k in ("payment_id", "invoice_id", "amount_cents", "kind", "status")} == {
        "payment_id": "PAY-9001", "invoice_id": "INV-1042", "amount_cents": USD60K, "kind": "APPLICATION", "status": "ACTIVE"}
    je = db.journal_entries.find_one({"tenant_id": "acme", "journal_entry_id": "JE-PAY-9001-APP-01"})
    assert je["entry_type"] == "PAYMENT_APPLICATION"
    assert je["debit_lines"] == [{"account": "UNAPPLIED_CASH:PAY-9001", "amount_cents": USD60K}]
    assert je["credit_lines"] == [{"account": "ACCOUNTS_RECEIVABLE:INV-1042", "amount_cents": USD60K}]
    assert je["allocation_id"] == "ALLOC-PAY-9001-01" and je["reference_invoice_id"] == "INV-1042"

    lv = ledger.ledger_view("acme")
    inv = {i["invoice_id"]: i for i in lv["invoices"]}
    assert (inv["INV-1042"]["outstanding_amount_cents"], inv["INV-1042"]["status"]) == (0, "PAID")
    assert (inv["INV-1047"]["outstanding_amount_cents"], inv["INV-1047"]["status"]) == (USD60K, "OVERDUE")
    pay = next(p for p in lv["payments"] if p["payment_id"] == "PAY-9001")
    assert (pay["allocated_cents"], pay["unapplied_cents"], pay["status"]) == (USD60K, 0, "APPLIED")
    bal = _balances(db, "acme")
    assert bal["UNAPPLIED_CASH:PAY-9001"] == 0 and bal["ACCOUNTS_RECEIVABLE:INV-1042"] == 0
    assert lv["summary"]["cash_received_cents"] == USD60K
    assert lv["summary"]["ar_ledger_cents"] == lv["summary"]["outstanding_receivables_cents"] == USD60K
    # the (wrong but well-formed) application satisfies every accounting invariant
    res = sim.simulate(ledger.build_snapshot("acme", flow.context()), {"operations": []})
    assert res["verdict"] == "PASS" and _hard_failures(res) == []


# ------------------------------------------------------------------------------------------- plan B: compensating fix
def test_compensating_reversal_and_reallocation(flow, db):
    inc = flow.detect("acme")
    jes_before = _jes(db, "acme")
    alloc_before = db.payment_allocations.find_one({"tenant_id": "acme", "allocation_id": "ALLOC-PAY-9001-01"})
    v_before = ledger.get_state_version("acme")

    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    assert out["status"] == "RECOVERED", out.get("error")
    plan_b = flow.plans("acme", inc["incident_id"])["B"]
    assert plan_b["strategy_class"] == "compensating" and plan_b["status"] == "EXECUTED"
    assert out["selected_plan_id"] == plan_b["plan_id"]

    lv = ledger.ledger_view("acme")
    inv = {i["invoice_id"]: i for i in lv["invoices"]}
    assert (inv["INV-1042"]["outstanding_amount_cents"], inv["INV-1042"]["status"]) == (USD60K, "OPEN")
    assert (inv["INV-1047"]["outstanding_amount_cents"], inv["INV-1047"]["status"]) == (0, "PAID")
    bal = _balances(db, "acme")
    assert sim.root_balance(bal, "CASH") == USD60K
    assert sim.root_balance(bal, "ACCOUNTS_RECEIVABLE") == USD60K
    assert sim.root_balance(bal, "UNAPPLIED_CASH") == 0
    assert bal["ACCOUNTS_RECEIVABLE:INV-1042"] == USD60K and bal["ACCOUNTS_RECEIVABLE:INV-1047"] == 0
    s = lv["summary"]
    assert (s["cash_received_cents"], s["ar_ledger_cents"], s["outstanding_receivables_cents"], s["unapplied_cash_cents"]) == \
        (USD60K, USD60K, USD60K, 0)

    # payment allocated exactly once
    active = list(db.payment_allocations.find({"tenant_id": "acme", "payment_id": "PAY-9001", "kind": "APPLICATION",
                                               "status": "ACTIVE"}))
    assert len(active) == 1 and active[0]["invoice_id"] == "INV-1047" and active[0]["amount_cents"] == USD60K
    pay = next(p for p in lv["payments"] if p["payment_id"] == "PAY-9001")
    assert (pay["allocated_cents"], pay["unapplied_cents"], pay["status"]) == (USD60K, 0, "APPLIED")

    # original allocation is reversed (not deleted / edited), linked to a REVERSAL record
    orig = db.payment_allocations.find_one({"tenant_id": "acme", "allocation_id": "ALLOC-PAY-9001-01"})
    assert orig["status"] == "REVERSED" and orig["reversed_by"]
    for k in ("payment_id", "invoice_id", "amount_cents", "kind", "created_at", "created_by"):
        assert orig[k] == alloc_before[k]
    rev = db.payment_allocations.find_one({"tenant_id": "acme", "allocation_id": orig["reversed_by"]})
    assert (rev["kind"], rev["status"], rev["reversal_of"], rev["amount_cents"]) == ("REVERSAL", "POSTED", "ALLOC-PAY-9001-01", USD60K)

    # original journal entries are byte-for-byte unchanged; exactly two entries were appended
    jes_after = _jes(db, "acme")
    for je_id, doc in jes_before.items():
        assert jes_after[je_id] == doc, f"{je_id} was modified"
    added = [jes_after[k] for k in set(jes_after) - set(jes_before)]
    assert sorted(j["entry_type"] for j in added) == ["APPLICATION_REVERSAL", "PAYMENT_APPLICATION"]
    comp = next(j for j in added if j["entry_type"] == "APPLICATION_REVERSAL")
    assert comp["compensates_entry_id"] == "JE-PAY-9001-APP-01"
    assert comp["debit_lines"] == [{"account": "ACCOUNTS_RECEIVABLE:INV-1042", "amount_cents": USD60K}]
    assert comp["credit_lines"] == [{"account": "UNAPPLIED_CASH:PAY-9001", "amount_cents": USD60K}]
    assert comp["incident_id"] == inc["incident_id"]
    app = next(j for j in added if j["entry_type"] == "PAYMENT_APPLICATION")
    assert app["credit_lines"] == [{"account": "ACCOUNTS_RECEIVABLE:INV-1047", "amount_cents": USD60K}]
    assert app["compensates_entry_id"] is None

    # dependent state corrected in the same commit
    col = db.collection_actions.find_one({"tenant_id": "acme", "invoice_id": "INV-1047"})
    assert col["status"] == "CANCELED" and col["canceled_by_incident"] == inc["incident_id"]
    assert [l["invoice_id"] for l in lv["forecast"]["lines"]] == ["INV-1042"]
    ex = out["execution"]
    assert ex["status"] == "COMMITTED" and ex["state_version_before"] == v_before
    assert ex["state_version_after"] == v_before + 1 == ledger.get_state_version("acme")
    assert sorted(ex["journal_entries_added"]) == sorted(j["journal_entry_id"] for j in added)


# ------------------------------------------------------------------------------------------- invariant rejections
def test_naive_plan_double_allocation_rejected(flow):
    inc = flow.detect("acme")
    snap = ledger.build_snapshot("acme", flow.context(inc))
    res = sim.simulate(snap, {"incident_id": inc["incident_id"],
                              "operations": [{"type": "APPLY_PAYMENT", "payment_id": "PAY-9001", "invoice_id": "INV-1047",
                                              "amount_cents": USD60K}]})
    assert res["verdict"] == "FAIL"
    chk = _check(res, "PAYMENT_NOT_OVERALLOCATED")
    assert chk["passed"] is False and chk["severity"] == "HARD"
    assert "PAY-9001 allocated 12000000 > available 6000000" in chk["detail"]
    assert res["diff"]["payment_allocated_after_cents"] == 2 * USD60K


def test_negative_invoice_balance_rejected_by_simulator(flow):
    inc = flow.detect("acme")  # INV-1042 already has 0 outstanding
    snap = ledger.build_snapshot("acme", flow.context(inc))
    res = sim.simulate(snap, {"incident_id": inc["incident_id"],
                              "operations": [{"type": "REVERSE_ALLOCATION", "allocation_id": "ALLOC-PAY-9001-01"},
                                             {"type": "APPLY_PAYMENT", "payment_id": "PAY-9001", "invoice_id": "INV-1047",
                                              "amount_cents": USD60K + 1}]})
    chk = _check(res, "INVOICE_BALANCE_NON_NEGATIVE")
    assert chk["passed"] is False and "INV-1047 = -1" in chk["detail"]
    assert res["verdict"] == "FAIL"


def test_negative_invoice_balance_rejected_by_ledger(flow, db):
    flow.create_incident("acme")  # INV-1042 outstanding is now 0
    second = {**PAY, "payment_id": "PAY-TEST-0002", "received_at": "2026-12-05T10:00:00Z"}
    agents.receive_payment("acme", second)
    before = flow.counts("acme")
    v0 = ledger.get_state_version("acme")
    decision = {"decision": "APPLY", "invoice_id": "INV-1042", "request_clarification": False, "memory_ids_used": [],
                "ignored_memory_ids": [], "retrieved_memory_ids": [], "evidence_ids_used": [], "candidate_invoices": [],
                "rationale": "test: forced over-application", "mode": "legacy", "memory_provider": "test",
                "memory_mode": "LOCAL", "reasoning": {"provider": "test", "mode": "LOCAL"}}
    with pytest.raises(ledger.CommitRejected, match="negative"):
        agents.commit_allocation_decision("acme", second, decision, agent_version="test")
    assert flow.counts("acme") == before  # whole transaction rolled back (no JE, no allocation)
    assert db.journal_entries.find_one({"tenant_id": "acme", "journal_entry_id": "JE-PAY-TEST-0002-APP-01"}) is None
    assert db.invoices.find_one({"tenant_id": "acme", "invoice_id": "INV-1042"})["outstanding_amount_cents"] == 0
    assert ledger.get_state_version("acme") == v0


@pytest.mark.parametrize("debit,credit", [
    ([100], [99]),            # unbalanced
    ([0], [0]),               # zero-value entry
    ([100.0], [100.0]),       # float money
    ([-5, 105], [100]),       # balanced but contains a negative line
    ([True], [True]),         # bool is not integer cents
], ids=["unbalanced", "zero", "float", "negative-line", "bool"])
def test_invalid_journal_entry_rejected(db, debit, credit):
    before = db.journal_entries.count_documents({"tenant_id": "acme"})
    je = {"journal_entry_id": "JE-TEST-BAD", "entry_type": "PAYMENT_APPLICATION",
          "debit_lines": [{"account": "UNAPPLIED_CASH:PAY-X", "amount_cents": a} for a in debit],
          "credit_lines": [{"account": "ACCOUNTS_RECEIVABLE:INV-1047", "amount_cents": a} for a in credit]}
    with pytest.raises(ledger.CommitRejected):
        ledger.post_journal_entry("acme", je)
    assert db.journal_entries.count_documents({"tenant_id": "acme"}) == before
    assert db.journal_entries.find_one({"journal_entry_id": "JE-TEST-BAD"}) is None


def test_simulator_detects_tampered_unbalanced_entry(flow):
    inc = flow.detect("acme")
    snap = ledger.build_snapshot("acme", flow.context(inc))
    clean = sim.simulate(snap, {"incident_id": inc["incident_id"], "operations": []})
    assert _check(clean, "JOURNAL_BALANCED")["passed"] is True
    tampered = copy.deepcopy(snap)
    je = next(j for j in tampered["journal_entries"] if j["journal_entry_id"] == "JE-PAY-9001-APP-01")
    je["credit_lines"][0]["amount_cents"] -= 1
    res = sim.simulate(tampered, {"incident_id": inc["incident_id"], "operations": []})
    chk = _check(res, "JOURNAL_BALANCED")
    assert chk["passed"] is False and "JE-PAY-9001-APP-01" in chk["detail"]
    assert res["verdict"] == "FAIL"
    assert sim.snapshot_hash(tampered) != sim.snapshot_hash(snap)


# ------------------------------------------------------------------------------------------- cash
def test_cash_unchanged_during_reallocation(flow, db):
    inc = flow.detect("acme")
    cash_before = sim.root_balance(_balances(db, "acme"), "CASH")
    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    assert out["status"] == "RECOVERED"
    plan_b = flow.plans("acme", inc["incident_id"])["B"]
    chk = next(r for r in plan_b["validation_results"] if r["code"] == "CASH_UNCHANGED_FOR_REALLOCATION")
    assert chk["passed"] is True and chk["severity"] == "HARD"
    assert plan_b["diff"]["cash_before_cents"] == plan_b["diff"]["cash_after_cents"] == USD60K
    assert plan_b["diff"]["external_cash_movement_cents"] == 0
    assert sim.root_balance(_balances(db, "acme"), "CASH") == cash_before == USD60K
    cash_entries = [j["journal_entry_id"] for j in db.journal_entries.find({"tenant_id": "acme"})
                    if any(l["account"] == "CASH" for l in j["debit_lines"] + j["credit_lines"])]
    assert cash_entries == ["JE-PAY-9001-RECEIPT"]


# ------------------------------------------------------------------------------------------- idempotency
def test_duplicate_recovery_execution_is_already_committed(flow, db):
    inc = flow.run("borealis")  # stops at AWAITING_APPROVAL: nothing committed yet
    assert inc["status"] == "AWAITING_APPROVAL"
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": inc["selected_plan_id"]})
    before = flow.counts("borealis")
    v0 = ledger.get_state_version("borealis")

    first = ledger.commit_plan("borealis", inc, plan)
    second = ledger.commit_plan("borealis", inc, plan)
    assert first["status"] == "COMMITTED" and second["status"] == "ALREADY_COMMITTED"
    assert second["execution_key"] == first["execution_key"]
    assert second["journal_entries_added"] == first["journal_entries_added"]
    after = flow.counts("borealis")
    assert after["journal_entries"] == before["journal_entries"] + 2
    assert after["recovery_executions"] == 1 and after["memory_outbox"] == 1
    assert ledger.get_state_version("borealis") == v0 + 1


def test_duplicate_execution_after_recovery_is_noop(flow, db):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED"
    plan = db.recovery_plans.find_one({"tenant_id": "acme", "plan_id": inc["selected_plan_id"]})
    before, v0 = flow.counts("acme"), ledger.get_state_version("acme")
    again = ledger.commit_plan("acme", inc, plan)
    assert again["status"] == "ALREADY_COMMITTED"
    assert again["execution_key"] == inc["execution"]["execution_key"]
    assert flow.counts("acme") == before and ledger.get_state_version("acme") == v0


def test_concurrent_duplicate_commits_apply_once(flow, db):
    inc = flow.run("borealis")
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": inc["selected_plan_id"]})
    before = flow.counts("borealis")
    results, errors = [], []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        try:
            results.append(ledger.commit_plan("borealis", inc, plan)["status"])
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    # one commit wins; the other either sees ALREADY_COMMITTED or is rejected as stale -- never a double apply
    assert results.count("COMMITTED") == 1
    assert len(results) + len(errors) == 2
    assert all(isinstance(e, ledger.StaleStateError) for e in errors)
    after = flow.counts("borealis")
    assert after["journal_entries"] == before["journal_entries"] + 2 and after["recovery_executions"] == 1
    active = db.payment_allocations.count_documents({"tenant_id": "borealis", "payment_id": "PAY-9001",
                                                     "kind": "APPLICATION", "status": "ACTIVE"})
    assert active == 1


def test_duplicate_evidence_delivery_is_idempotent(flow, db):
    flow.create_incident("acme")
    r = scenarios.corrective_remittance()
    env = evidence.issue_synthetic(r["source_type"], r["source_identifier"], r["content"], r["related_entity_ids"])
    ev1, created1 = evidence.ingest("acme", env)
    ev2, created2 = evidence.ingest("acme", copy.deepcopy(env))
    assert created1 is True and created2 is False
    assert ev1["evidence_id"] == ev2["evidence_id"] and ev1["verified"] is True
    assert db.evidence.count_documents({"tenant_id": "acme", "content_hash": ev1["content_hash"]}) == 1

    inc1, c1 = incident_detector.detect("acme", ev1)
    inc2, c2 = incident_detector.detect("acme", ev2)
    assert c1 is True and c2 is False and inc1["incident_id"] == inc2["incident_id"]
    # a redelivery through the detector entry point does not open or start a second incident
    inc3 = incident_detector.handle_new_evidence("acme", ev2, via="direct")
    assert inc3["incident_id"] == inc1["incident_id"]
    assert db.incidents.count_documents({"tenant_id": "acme"}) == 1
    assert recovery_orchestrator._running == set()


# ------------------------------------------------------------------------------------------- reporting
def test_summary_reports_no_misallocation_after_correction(flow, db):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED"
    s = ledger.ledger_view("acme")["summary"]
    assert s["misallocated_cents"] == 0 and s["incidents_open"] == 0


def test_summary_misallocation_cleared_after_unverified_then_verified_remittance(flow, db):
    flow.create_incident("acme")
    content = scenarios.corrective_remittance()["content"]
    untrusted = evidence.issue_synthetic("BANK_REMITTANCE", "customer-email-forward", content, ["PAY-9001"])
    ev_bad, _ = evidence.ingest("acme", untrusted)
    first = incident_detector.handle_new_evidence("acme", ev_bad, via="direct")
    assert first["status"] == "INSUFFICIENT_EVIDENCE"
    ev_ok, _ = flow.deliver_remittance("acme")
    second, created = incident_detector.detect("acme", ev_ok)
    assert created and second["incident_id"] != first["incident_id"]
    assert recovery_orchestrator.run_recovery("acme", second["incident_id"])["status"] == "RECOVERED"
    # the books are correct: PAY-9001 is applied once, to INV-1047
    active = list(db.payment_allocations.find({"tenant_id": "acme", "payment_id": "PAY-9001", "kind": "APPLICATION",
                                               "status": "ACTIVE"}))
    assert [a["invoice_id"] for a in active] == ["INV-1047"]
    assert ledger.ledger_view("acme")["summary"]["misallocated_cents"] == 0
