"""Memory: validated lessons with provenance, supersession, guarded use, tenant scoping, outbox resilience."""
from __future__ import annotations

from datetime import datetime

import pytest

from app.fixtures import scenarios
from app.integrations import providers
from app.integrations.base import ProviderError
from app.integrations.local_providers import LocalMemoryProvider
from app.services import agents, demo, memory_learning, policy_engine, recovery_orchestrator

pytestmark = pytest.mark.usefixtures("fresh_tenants")

MERIDIAN = scenarios.MERIDIAN
HEUR = {t: f"MEM-{t}-meridian-heuristic" for t in ("acme", "borealis")}
LESSON = {t: f"MEM-{t}-lesson-0001" for t in ("acme", "borealis")}


def _records(tenant):
    return {r["memory_id"]: r for r in memory_learning.memory_view(tenant)["records"]}


def _new_payment(pid="PAY-TEST-0077", amount=6_000_000, memo="Meridian enterprise payment"):
    return {"payment_id": pid, "customer_id": MERIDIAN, "amount_cents": amount, "currency": "USD",
            "received_at": "2026-12-05T17:00:00Z", "original_memo": memo, "bank_reference": "ACH-ORIG-MRDN-4471"}


def _parse_ts(v):
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if isinstance(v, str) else v


# ------------------------------------------------------------------------------------------- lesson + provenance
def test_validated_correction_produces_scoped_lesson(flow, db):
    inc = flow.run("acme")
    assert inc["status"] == "RECOVERED"
    rec = db.memory_records.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]})
    assert rec is not None
    assert rec["memory_type"] == "LESSON" and rec["status"] == "ACTIVE" and rec["verified"] is True
    assert rec["tenant_id"] == "acme" and rec["customer_id"] == MERIDIAN
    assert rec["incident_id"] == inc["incident_id"]
    assert rec["source_evidence_ids"] == inc["evidence_ids"] and rec["source_evidence_ids"][0].startswith("EV-")
    assert rec["scope"]["customer_id"] == MERIDIAN and rec["scope"]["tenant_id"] == "acme"
    assert "permission" in rec["scope"]["not_valid_for"]
    assert rec["directive"]["kind"] == "REQUIRE_VERIFIED_REMITTANCE"
    assert rec["human_intervention_required"] is False
    assert rec["sync_status"] == "SYNCED" and rec["sync_provider"] == "local-memory"
    assert isinstance(rec["created_at"], datetime) and isinstance(rec["updated_at"], datetime)

    prov = rec["provenance"]
    ex = inc["execution"]
    assert prov["incident_id"] == inc["incident_id"]
    assert prov["invalidated_memory_ids"] == [HEUR["acme"]]
    assert "committed" in prov["validation_outcome"]
    refs = prov["financial_correction_refs"]
    assert refs["execution_key"] == ex["execution_key"]
    assert refs["journal_entries"] == ex["journal_entries_added"] and len(refs["journal_entries"]) == 2
    assert refs["allocations"] == ex["allocations_added"]
    assert prov["committed_at"] == ex["committed_at"]
    assert _parse_ts(prov["learned_at"]) >= _parse_ts(prov["committed_at"])
    assert prov["approval_id"] is None

    mu = inc["memory_update"]
    assert mu["status"] == "SYNCED" and mu["lesson_memory_id"] == LESSON["acme"]
    assert mu["superseded_memory_ids"] == [HEUR["acme"]] and mu["provider"] == "local-memory"
    keys = {(d["from_node_id"], d["to_node_id"], d["relationship_type"]) for d in db.dependencies.find({"tenant_id": "acme"})}
    assert (inc["incident_id"], LESSON["acme"], "INCIDENT_PRODUCED_LESSON") in keys
    assert (LESSON["acme"], HEUR["acme"], "LESSON_SUPERSEDES") in keys
    assert db.local_memory_store.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]}) is not None


def test_lesson_after_human_approval_records_intervention(flow, db):
    inc = flow.run("borealis")
    flow.approve("borealis", inc["approval_id"])
    rec = db.memory_records.find_one({"tenant_id": "borealis", "memory_id": LESSON["borealis"]})
    assert rec["human_intervention_required"] is True
    assert rec["provenance"]["approval_id"] == inc["approval_id"]
    assert rec["tenant_id"] == "borealis" and rec["incident_id"] == inc["incident_id"]


def test_heuristic_superseded_and_cannot_authorize(flow, db):
    before = _records("acme")[HEUR["acme"]]
    assert before["status"] == "UNVERIFIED" and before["can_authorize"] is False
    flow.run("acme")
    recs = _records("acme")
    h = recs[HEUR["acme"]]
    assert h["status"] == "SUPERSEDED" and h["superseded_by"] == LESSON["acme"]
    assert h["can_authorize"] is False and memory_learning.can_authorize(h) is False
    assert h["version"] == before["version"] + 1
    assert recs[LESSON["acme"]]["can_authorize"] is True
    assert db.local_memory_store.find_one({"tenant_id": "acme", "memory_id": HEUR["acme"]})["superseded_by"] == LESSON["acme"]


def test_superseded_memory_is_ignored_by_guarded_agent(flow):
    flow.run("acme")
    pay = _new_payment()
    d = agents.decide_allocation("acme", pay, mode="guarded", session_id="sess-test-guarded")
    assert HEUR["acme"] in d["retrieved_memory_ids"]  # retrieval still returns it...
    assert HEUR["acme"] in d["ignored_memory_ids"]    # ...but the registry status makes the agent ignore it
    assert HEUR["acme"] not in d["memory_ids_used"]
    assert LESSON["acme"] in d["memory_ids_used"]
    # lesson: ambiguous memo + no verified remittance → hold as unapplied and ask
    assert d["decision"] == "HOLD_UNAPPLIED" and d["request_clarification"] is True
    retrieved = {m["memory_id"]: m for m in d["retrieved_memories"]}
    assert retrieved[HEUR["acme"]]["status"] == "SUPERSEDED" and retrieved[HEUR["acme"]]["can_authorize"] is False
    # even the legacy agent no longer follows a superseded heuristic
    legacy = agents.decide_allocation("acme", pay, mode="legacy", session_id=None, emit=False)
    assert HEUR["acme"] not in legacy["memory_ids_used"]


def test_guarded_agent_never_follows_unverified_heuristic(flow):
    # before any incident: the heuristic is UNVERIFIED; legacy follows it, guarded does not
    agents.receive_payment("acme", scenarios.incident_payment())
    pay = scenarios.incident_payment()
    legacy = agents.decide_allocation("acme", pay, mode="legacy", session_id=None, emit=False)
    guarded = agents.decide_allocation("acme", pay, mode="guarded", session_id="sess-test", emit=False)
    assert legacy["memory_ids_used"] == [HEUR["acme"]] and legacy["invoice_id"] == "INV-1042"
    assert HEUR["acme"] in guarded["ignored_memory_ids"] and HEUR["acme"] not in guarded["memory_ids_used"]
    assert guarded["decision"] == "HOLD_UNAPPLIED"


# ------------------------------------------------------------------------------------------- authority boundaries
def test_one_time_approval_does_not_become_standing_permission(flow, db):
    inc = flow.run("borealis")
    recs_before = _records("borealis")
    policy_before = list(db.policies.find({"tenant_id": "borealis"}, {"_id": 0}))
    out = flow.approve("borealis", inc["approval_id"], feedback_type="ONE_TIME_APPROVAL")
    assert out["incident"]["status"] == "RECOVERED" and out["feedback_memory"] is None

    recs_after = _records("borealis")
    assert set(recs_after) - set(recs_before) == {LESSON["borealis"]}  # no approval-derived memory
    authorizing = [m for m, r in recs_after.items() if r["can_authorize"]]
    assert authorizing == [LESSON["borealis"]]
    lesson = recs_after[LESSON["borealis"]]
    assert lesson["directive"]["kind"] == "REQUIRE_VERIFIED_REMITTANCE"  # an evidence rule, not a permission
    assert "permission" in lesson["scope"]["not_valid_for"]
    assert list(db.policies.find({"tenant_id": "borealis"}, {"_id": 0})) == policy_before
    appr = db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})
    assert appr["status"] == "CONSUMED" and appr["scope"] == "ONE_TIME"
    plan_b = flow.plans("borealis", inc["incident_id"])["B"]
    assert policy_engine.evaluate("borealis", plan_b["operations"], verdict="PASS",
                                  evidence_verified=True)["decision"] == policy_engine.REQUIRE_APPROVAL


def test_learned_lesson_does_not_cross_tenants(flow, db):
    flow.run("acme")
    assert db.memory_records.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]}) is not None
    query = agents.allocation_query(_new_payment(), "Meridian Technologies")

    recall = memory_learning.recall_for_agent("borealis", MERIDIAN, query, session_id="sess-b")
    ids = [m["memory_id"] for m in recall["memories"]]
    assert ids and all(i.startswith("MEM-borealis-") for i in ids)
    raw = providers.memory().recall_context("borealis", MERIDIAN, query + " lesson verified remittance", top_k=50)
    assert raw and all(h["memory_id"].startswith("MEM-borealis-") for h in raw)

    view = memory_learning.memory_view("borealis")
    assert view["records"] and all(r["tenant_id"] == "borealis" for r in view["records"])
    assert not any("acme" in r["memory_id"] for r in view["records"])
    assert not any(r["memory_type"] == "LESSON" for r in view["records"])
    assert view["outbox"] == []
    assert next(r for r in view["records"] if r["memory_id"] == HEUR["borealis"])["status"] == "UNVERIFIED"

    d = agents.decide_allocation("borealis", _new_payment(), mode="guarded", session_id="sess-b2")
    assert not any("acme" in m for m in d["retrieved_memory_ids"] + d["memory_ids_used"])
    run = demo.run_learning_test("borealis")
    used = [m for c in run["cases"] for m in c["rewind"]["memory_ids_used"] + [r["memory_id"] for r in c["retrieved_memories"]]]
    assert not any("acme" in m for m in used)
    assert run["summary"]["rewind_correct"] < run["summary"]["cases"]  # borealis never learned the lesson


def test_new_payment_scenario_retrieves_learned_lesson(flow, db):
    assert flow.run("acme")["status"] == "RECOVERED"
    run = demo.run_learning_test("acme")
    assert run["summary"] == {"baseline_correct": 0, "rewind_correct": 2, "cases": 2}
    cases = {c["case_id"]: c for c in run["cases"]}
    for c in cases.values():
        assert LESSON["acme"] in c["rewind"]["memory_ids_used"]
        assert HEUR["acme"] in c["rewind"]["ignored_memory_ids"]
        assert c["baseline"]["memory_ids_used"] == [HEUR["acme"]]
        assert any(m["memory_id"] == LESSON["acme"] and m["status"] == "ACTIVE" for m in c["retrieved_memories"])
    a, b = cases["PAY-9107"], cases["PAY-9112"]
    assert (a["baseline"]["decision"], a["baseline"]["invoice_id"]) == ("APPLY", "INV-2051")
    assert (a["rewind"]["decision"], a["rewind"]["invoice_id"], a["rewind"]["correct"]) == ("APPLY", "INV-2058", True)
    assert a["rewind"]["evidence_ids_used"]
    assert (b["rewind"]["decision"], b["rewind"]["requested_clarification"], b["rewind"]["correct"]) == ("HOLD_UNAPPLIED", True, True)
    assert b["baseline"]["decision"] == "APPLY" and b["baseline"]["correct"] is False
    # the guarded decisions were really committed to the ledger
    alloc = db.payment_allocations.find_one({"tenant_id": "acme", "payment_id": "PAY-9107", "status": "ACTIVE"})
    assert alloc["invoice_id"] == "INV-2058"
    assert db.payment_allocations.count_documents({"tenant_id": "acme", "payment_id": "PAY-9112"}) == 0
    # replaying returns the recorded run rather than re-applying payments
    again = demo.run_learning_test("acme")
    assert again.get("replayed") is True and again["run_id"] == run["run_id"]


def test_learning_test_without_lesson_is_not_perfect(flow):
    run = demo.run_learning_test("acme")  # no incident recovered → no lesson
    assert run["summary"]["rewind_correct"] < 2
    assert not any(m.startswith("MEM-acme-lesson") for c in run["cases"] for m in c["rewind"]["memory_ids_used"])


# ------------------------------------------------------------------------------------------- provider failure
class FailingSyncMemory(LocalMemoryProvider):
    """Local memory whose write path (remember_verified) is down; recall keeps working."""

    def remember_verified(self, tenant_id, memory):
        raise ProviderError("simulated memory provider outage")


def test_memory_provider_failure_leaves_sync_pending_then_retries(flow, db, default_providers):
    inc = flow.detect("acme")
    providers.set_providers(memory_p=FailingSyncMemory(reason="test outage"))
    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    assert out["status"] == "MEMORY_SYNC_PENDING", out.get("error")
    inc_doc = flow.incident("acme", inc["incident_id"])
    mu = inc_doc["memory_update"]
    assert mu["status"] == "PENDING" and "simulated memory provider outage" in mu["last_error"] and mu["attempts"] == 1
    ob = list(db.memory_outbox.find({"tenant_id": "acme"}))
    assert len(ob) == 1 and ob[0]["status"] == "FAILED" and "ProviderError" in ob[0]["last_error"]
    # the financial correction is committed regardless of memory availability
    assert inc_doc["execution"]["status"] == "COMMITTED"
    assert db.recovery_executions.count_documents({"tenant_id": "acme"}) == 1
    inv = {i["invoice_id"]: i["outstanding_amount_cents"] for i in db.invoices.find({"tenant_id": "acme"})}
    assert inv == {"INV-1042": 6_000_000, "INV-1047": 0}
    # registry stays authoritative: lesson recorded (sync FAILED), heuristic already superseded
    lesson = db.memory_records.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]})
    assert lesson["sync_status"] == "FAILED" and lesson["last_sync_error"]
    assert db.memory_records.find_one({"tenant_id": "acme", "memory_id": HEUR["acme"]})["status"] == "SUPERSEDED"
    assert db.local_memory_store.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]}) is None
    je_count = db.journal_entries.count_documents({"tenant_id": "acme"})

    # still down: retry keeps it pending (never reported as success)
    assert recovery_orchestrator.retry_memory_sync("acme")[0]["status"] == "MEMORY_SYNC_PENDING"

    providers.set_providers(memory_p=default_providers[0])
    results = recovery_orchestrator.retry_memory_sync("acme")
    assert [r["status"] for r in results] == ["RECOVERED"]
    inc_doc = flow.incident("acme", inc["incident_id"])
    assert inc_doc["memory_update"]["status"] == "SYNCED" and inc_doc["memory_update"]["attempts"] == 3
    ob = db.memory_outbox.find_one({"tenant_id": "acme"})
    assert ob["status"] == "DONE" and ob["last_error"] is None and ob["retry_count"] == 3
    assert db.memory_records.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]})["sync_status"] == "SYNCED"
    assert db.local_memory_store.find_one({"tenant_id": "acme", "memory_id": LESSON["acme"]}) is not None
    assert db.journal_entries.count_documents({"tenant_id": "acme"}) == je_count  # no second financial commit
    assert [h["status"] for h in inc_doc["stage_history"]][-3:] == ["MEMORY_SYNC_PENDING", "MEMORY_UPDATING", "RECOVERED"]
