"""End-to-end: seed → incident → evidence → detect → trace → simulate → validate → commit → learn → replay,
plus the FastAPI surface through TestClient (lifespan runs with ENABLE_CHANGE_STREAMS=false)."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.services import demo, events, ledger
from app.services.incident_detector import watcher

pytestmark = pytest.mark.usefixtures("fresh_tenants")

USD60K = 6_000_000
HEUR = "MEM-acme-meridian-heuristic"
LESSON = "MEM-acme-lesson-0001"
STAGES = ["DETECTED", "INVESTIGATING", "IMPACT_TRACED", "PLANNING", "SIMULATING", "VALIDATING", "EXECUTING",
          "MEMORY_UPDATING", "RECOVERED"]


@pytest.fixture
def client(fresh_tenants):
    from app.main import app

    with TestClient(app) as c:
        yield c


def _poll(client, incident_id, tenant, statuses, timeout=30.0):
    deadline = time.time() + timeout
    body = None
    while time.time() < deadline:
        r = client.get(f"/api/incidents/{incident_id}", params={"tenant_id": tenant})
        assert r.status_code == 200, r.text
        body = r.json()
        if body["incident"]["status"] in statuses:
            return body
        time.sleep(0.05)
    raise AssertionError(f"{incident_id} stuck in {body and body['incident']['status']}")


# ------------------------------------------------------------------------------------------- service-level workflow
def test_full_acme_workflow(flow, db):
    # seed (fixture) → original mistake
    created = demo.create_incident("acme")
    assert (created["decision"], created["invoice_id"], created["memory_ids_used"]) == ("APPLY", "INV-1042", [HEUR])
    assert created["collection_actions"] == ["COL-INV-1047-01"]

    # corrective evidence → autonomous detection → background recovery
    sub = demo.submit_evidence("acme")
    assert sub["detection"] == "direct" and sub["duplicate_delivery"] is False and sub["incident_id"]
    inc = flow.wait_for("acme", sub["incident_id"], {"RECOVERED", "FAILED", "STALE_STATE", "MEMORY_SYNC_PENDING"})
    assert inc["status"] == "RECOVERED", inc.get("error")
    assert [h["status"] for h in inc["stage_history"]] == STAGES

    # detect / trace
    assert inc["contradiction"] == {"field": "invoice_id", "current_value": "INV-1042", "verified_value": "INV-1047",
                                    "payment_id": "PAY-9001", "allocation_id": "ALLOC-PAY-9001-01"}
    assert inc["investigation"]["provider"] == "deterministic-reasoner" and inc["investigation"]["mode"] == "LOCAL"
    assert inc["root_memory_ids"] == [HEUR]
    assert inc["blast_radius"]["misallocated_amount_cents"] == USD60K and inc["blast_radius"]["naive_sum_cents"] == 18_000_000
    # simulate / validate
    plans = flow.plans("acme", inc["incident_id"])
    assert {k: (p["verdict"], p["status"]) for k, p in plans.items()} == {
        "A": ("FAIL", "REJECTED"), "B": ("PASS", "EXECUTED"), "C": ("REVIEW", "NOT_SELECTED")}
    assert all(p["simulation_provider"] == "local-subprocess" and p["sandbox_id"] for p in plans.values())
    # commit
    ex = inc["execution"]
    assert ex["status"] == "COMMITTED" and ex["sandbox_hash_match"] is True and ex["transaction"] == "mongodb-multi-document"
    lv = ledger.ledger_view("acme")
    s = lv["summary"]
    assert (s["cash_received_cents"], s["outstanding_receivables_cents"], s["unapplied_cash_cents"], s["misallocated_cents"]) == \
        (USD60K, USD60K, 0, 0)
    assert s["incidents_open"] == 0 and s["lessons_learned"] == 1
    # learn
    assert inc["memory_update"]["status"] == "SYNCED" and inc["memory_update"]["lesson_memory_id"] == LESSON
    types = {e["type"] for e in events.list_events("acme", incident_id=inc["incident_id"])}
    assert {"contradiction_detected", "root_cause", "impact", "plans", "sandbox", "validation", "selection", "policy",
            "commit", "memory_superseded", "memory_updated", "recovered"} <= types

    # duplicate delivery of the same remittance is a no-op (the evidence now agrees with the corrected ledger)
    je_count = db.journal_entries.count_documents({"tenant_id": "acme"})
    dup = demo.submit_evidence("acme")
    assert dup["duplicate_delivery"] is True and dup["evidence_id"] == sub["evidence_id"]
    assert dup["incident_id"] in (None, inc["incident_id"])
    flow.wait_for("acme", inc["incident_id"], {"RECOVERED"})
    assert db.incidents.count_documents({"tenant_id": "acme"}) == 1
    assert db.journal_entries.count_documents({"tenant_id": "acme"}) == je_count

    # replay on new, unseen payments
    run = demo.run_learning_test("acme")
    assert run["summary"] == {"baseline_correct": 0, "rewind_correct": 2, "cases": 2}
    assert all(LESSON in c["rewind"]["memory_ids_used"] for c in run["cases"])
    m = demo.metrics("acme")
    assert m["behavior"]["incidents_recovered"] == 1 and m["behavior"]["autonomous_recoveries"] == 1
    assert m["behavior"]["plans_simulated"] == 3 and m["behavior"]["plans_rejected_by_invariants"] == 1
    assert m["behavior"]["lessons_learned"] == 1 and m["behavior"]["learning_tests"] == 1
    assert m["behavior"]["learning_correct_rate_baseline"] == 0.0 and m["behavior"]["learning_correct_rate_rewind"] == 1.0
    assert m["financial"]["amount_corrected_cents"] == USD60K


# ------------------------------------------------------------------------------------------- HTTP surface
def test_http_read_endpoints_and_reset(client):
    assert watcher.active is False  # lifespan honoured ENABLE_CHANGE_STREAMS=false

    h = client.get("/api/health")
    assert h.status_code == 200
    hb = h.json()
    assert hb["status"] == "ok" and hb["change_stream"]["active"] is False
    pv = hb["providers"]
    assert pv["database"]["mode"] == "LIVE" and pv["database"]["name"] == "mongodb"
    assert (pv["memory"]["name"], pv["memory"]["mode"]) == ("local-memory", "LOCAL")
    assert (pv["sandbox"]["name"], pv["sandbox"]["mode"]) == ("local-subprocess", "LOCAL")
    assert (pv["reasoning"]["name"], pv["reasoning"]["mode"]) == ("deterministic-reasoner", "LOCAL")

    t = client.get("/api/tenants").json()
    tenants = {x["tenant_id"]: x for x in t}
    assert set(tenants) == {"acme", "borealis"} and all(x["seeded"] for x in t)
    assert tenants["acme"]["policy"]["autonomous_reallocation_limit_cents"] == 10_000_000
    assert tenants["acme"]["policy"]["approver_role"] == "controller"
    assert tenants["borealis"]["policy"]["autonomous_reallocation_limit_cents"] == 1_000_000
    assert tenants["borealis"]["policy"]["approver_role"] == "director"

    lg = client.get("/api/ledger", params={"tenant_id": "acme"})
    assert lg.status_code == 200
    lj = lg.json()
    assert [i["invoice_id"] for i in lj["invoices"]] == ["INV-1042", "INV-1047"]
    assert lj["summary"]["outstanding_receivables_cents"] == 12_000_000 and lj["payments"] == []
    assert client.get("/api/ledger", params={"tenant_id": "globex"}).status_code == 404

    # drive one incident over HTTP so the remaining endpoints have content
    assert client.post("/api/demo/create-incident", json={"tenant_id": "acme"}).status_code == 200
    assert client.post("/api/demo/create-incident", json={"tenant_id": "acme"}).status_code == 409
    sub = client.post("/api/demo/submit-evidence", json={"tenant_id": "acme"})
    assert sub.status_code == 200
    inc_id = sub.json()["incident_id"]
    detail = _poll(client, inc_id, "acme", {"RECOVERED", "FAILED", "STALE_STATE"})
    assert detail["incident"]["status"] == "RECOVERED"
    assert set(detail) >= {"incident", "evidence", "investigation", "blast_radius", "plans", "policy", "approval",
                           "execution", "memory_update"}
    assert detail["approval"] is None and detail["policy"]["decision"] == "AUTO_EXECUTE"
    assert [p["label"] for p in detail["plans"]] == ["A", "B", "C"]
    assert all("snapshot_context" not in p for p in detail["plans"])
    assert detail["evidence"][0]["verified"] is True and detail["evidence"][0]["content"]["invoice_id"] == "INV-1047"
    assert "investigation" not in detail["incident"]
    assert client.get(f"/api/incidents/{inc_id}", params={"tenant_id": "borealis"}).status_code == 404

    lst = client.get("/api/incidents", params={"tenant_id": "acme"}).json()
    assert [i["incident_id"] for i in lst] == [inc_id] and lst[0]["status"] == "RECOVERED"
    assert not any(k in lst[0] for k in ("investigation", "blast_radius", "execution", "memory_update"))
    assert client.get("/api/incidents", params={"tenant_id": "borealis"}).json() == []

    deps = client.get("/api/dependencies", params={"tenant_id": "acme"}).json()
    nodes = {n["id"]: n for n in deps["nodes"]}
    assert deps["root_ids"] == [HEUR] and deps["incident_id"] == inc_id
    assert nodes[HEUR]["status"] == "invalidated" and nodes[LESSON]["status"] == "repaired"
    assert all(e["source"] in nodes and e["target"] in nodes for e in deps["edges"])
    assert any(e["relationship"] == "MEMORY_INFLUENCED_ACTION" for e in deps["edges"])

    mem = client.get("/api/memory", params={"tenant_id": "acme"}).json()
    recs = {r["memory_id"]: r for r in mem["records"]}
    assert recs[HEUR]["status"] == "SUPERSEDED" and recs[LESSON]["memory_type"] == "LESSON"
    assert [o["status"] for o in mem["outbox"]] == ["DONE"]
    assert mem["provider"]["name"] == "local-memory"

    met = client.get("/api/metrics", params={"tenant_id": "acme"}).json()
    assert met["financial"]["cash_received_cents"] == USD60K and met["behavior"]["incidents_recovered"] == 1

    evs = client.get("/api/events", params={"tenant_id": "acme"}).json()
    seqs = [e["seq"] for e in evs]
    assert seqs == sorted(seqs) and all(e["tenant_id"] == "acme" for e in evs)
    later = client.get("/api/events", params={"tenant_id": "acme", "after_seq": seqs[len(seqs) // 2]}).json()
    assert later and all(e["seq"] > seqs[len(seqs) // 2] for e in later)
    only = client.get("/api/events", params={"tenant_id": "acme", "incident_id": inc_id}).json()
    assert only and all(e["incident_id"] == inc_id for e in only)

    # reset one tenant, then both
    r = client.post("/api/demo/reset", json={"tenant_id": "acme"})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["tenants"] == ["acme"]
    assert client.get("/api/incidents", params={"tenant_id": "acme"}).json() == []
    assert client.get("/api/ledger", params={"tenant_id": "acme"}).json()["summary"]["journal_entry_count"] == 2
    r = client.post("/api/demo/reset", json={})
    assert r.status_code == 200 and r.json()["tenants"] == ["acme", "borealis"]
    assert client.post("/api/demo/reset", json={"tenant_id": "globex"}).status_code == 422


def test_http_borealis_approval_and_policy_admin(client):
    from app.config import get_settings

    assert client.post("/api/demo/create-incident", json={"tenant_id": "borealis"}).status_code == 200
    inc_id = client.post("/api/demo/submit-evidence", json={"tenant_id": "borealis"}).json()["incident_id"]
    detail = _poll(client, inc_id, "borealis", {"AWAITING_APPROVAL", "FAILED", "STALE_STATE"})
    assert detail["incident"]["status"] == "AWAITING_APPROVAL"
    appr = detail["approval"]
    assert appr["status"] == "PENDING" and appr["required_role"] == "director" and appr["amount_cents"] == USD60K
    url = f"/api/approvals/{appr['approval_id']}/approve"

    r = client.post(url, json={"tenant_id": "borealis", "feedback_type": "STANDING_POLICY_CHANGE"})
    assert r.status_code == 403
    assert client.post(url, json={"tenant_id": "acme"}).status_code == 404  # approvals are tenant-scoped
    policy_body = {"autonomous_reallocation_limit_cents": 10_000_000, "reason": "test raise", "updated_by": "admin"}
    assert client.post("/api/policies/borealis", json=policy_body).status_code == 403
    assert client.post("/api/policies/borealis", json=policy_body, headers={"X-Admin-Token": "nope"}).status_code == 403

    ok = client.post(url, json={"tenant_id": "borealis", "approved_by": "director@borealis (test)"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["incident"]["status"] == "RECOVERED" and ok.json()["approval"]["status"] == "CONSUMED"
    assert client.post(url, json={"tenant_id": "borealis"}).status_code == 409
    tenants = {t["tenant_id"]: t for t in client.get("/api/tenants").json()}
    assert tenants["borealis"]["policy"]["version"] == 1
    assert tenants["borealis"]["policy"]["autonomous_reallocation_limit_cents"] == 1_000_000

    admin = client.post("/api/policies/borealis", json=policy_body, headers={"X-Admin-Token": get_settings().admin_token})
    assert admin.status_code == 200 and admin.json()["version"] == 2
    tenants = {t["tenant_id"]: t for t in client.get("/api/tenants").json()}
    assert tenants["borealis"]["policy"]["autonomous_reallocation_limit_cents"] == 10_000_000
