"""Simulation: isolated sandbox branches, invariant verdicts, authoritative re-validation, stale-state guards."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app.integrations.local_providers import SANDBOX_ROOT, LocalSubprocessSandboxProvider
from app.services import ledger, recovery_orchestrator, recovery_planner
from app.services import simulator as sim_service
from app.sim import rewind_sim as sim

pytestmark = pytest.mark.usefixtures("fresh_tenants")

USD60K = 6_000_000
SIM_PATH = Path(sim.__file__)


def _pending(flow, tenant="borealis"):
    """Run borealis to AWAITING_APPROVAL: plans are simulated but the ledger is untouched."""
    inc = flow.run(tenant)
    assert inc["status"] == "AWAITING_APPROVAL", inc.get("error")
    plans = flow.plans(tenant, inc["incident_id"])
    snapshot = ledger.build_snapshot(tenant, plans["A"]["snapshot_context"])
    return inc, plans, snapshot


def _check(results, code):
    return next(r for r in results if r["code"] == code)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------- branches
def test_all_branches_start_from_the_same_snapshot(flow, db):
    inc, plans, snapshot = _pending(flow)
    base = sim.snapshot_hash(snapshot)
    assert {p["base_snapshot_hash"] for p in plans.values()} == {base}
    run = sim_service.run_in_sandboxes("borealis", inc["incident_id"], snapshot, [plans[k] for k in "ABC"])
    assert run["provider"] == "local-subprocess" and run["mode"] == "LOCAL"
    assert len(run["branches"]) == 3
    for b in run["branches"]:
        assert b["error"] is None and b["exit_code"] == 0, b
        assert b["result"]["base_snapshot_hash"] == base
    envs = [b["environment_id"] for b in run["branches"]]
    assert len(set(envs)) == 3 and run["baseline_id"] not in envs
    # the persisted orchestrator run cross-checked every branch against the trusted re-execution
    assert all(p["authoritative_check"]["result_hash_match"] for p in plans.values())
    assert db.sandbox_runs.count_documents({"tenant_id": "borealis", "incident_id": inc["incident_id"]}) == 2


class RecordingSandbox(LocalSubprocessSandboxProvider):
    """LOCAL sandbox that records each environment's files right before cleanup."""

    def __init__(self):
        super().__init__(reason="test recorder")
        self.baseline_id = None
        self.fork_of: dict[str, str] = {}
        self.seen: dict[str, dict] = {}

    def create_baseline(self, snapshot, sim_source, labels):
        out = super().create_baseline(snapshot, sim_source, labels)
        self.baseline_id = out["baseline_id"]
        return out

    def fork_environment(self, baseline_id, candidate_id):
        out = super().fork_environment(baseline_id, candidate_id)
        self.fork_of[out["environment_id"]] = candidate_id
        return out

    def cleanup_environment(self, environment_id):
        d = self._dir(environment_id)
        snap = d / "snapshot.json"
        self.seen[environment_id] = {
            "dir": str(d.resolve()),
            "files": sorted(p.name for p in d.iterdir()),
            "snapshot_sha": _sha(snap),
            "snapshot_mode": stat.S_IMODE(snap.stat().st_mode),
            "snapshot_ino": snap.stat().st_ino,
            "plan": json.loads((d / "plan.json").read_text()) if (d / "plan.json").exists() else None,
        }
        super().cleanup_environment(environment_id)


TAMPER = '''
def _tamper_own_snapshot():
    """Test-only: a branch that rewrites its own copy of the baseline snapshot."""
    plan = json.load(open(sys.argv[2]))
    if plan.get("plan_id") == "PLAN-ROGUE":
        import os
        os.chmod(sys.argv[1], 0o644)
        snap = json.load(open(sys.argv[1]))
        snap["invoices"] = []
        snap["journal_entries"] = []
        with open(sys.argv[1], "w") as f:
            f.write(json.dumps(snap))


if __name__ == "__main__":
    _tamper_own_snapshot()
    sys.exit(main(sys.argv))
'''


def test_branches_are_isolated_from_each_other_and_the_baseline(flow):
    inc, plans, snapshot = _pending(flow)
    base_hash = sim.snapshot_hash(snapshot)
    payloads = [sim_service.sandbox_payload(plans[k]) for k in "ABC"]
    payloads.append({**sim_service.sandbox_payload(plans["B"]), "plan_id": "PLAN-ROGUE"})
    marker = 'if __name__ == "__main__":\n    sys.exit(main(sys.argv))'
    assert marker in sim_service.SIM_SOURCE
    rogue_source = sim_service.SIM_SOURCE.replace(marker, TAMPER)

    sb = RecordingSandbox()
    run = sb.run_branches(snapshot, rogue_source, payloads, {"tenant": "borealis", "incident": "test"})
    by_plan = {b["plan_id"]: b for b in run["branches"]}
    envs = [b["environment_id"] for b in run["branches"]]
    assert len(set(envs)) == 4 and sb.baseline_id not in envs

    base = sb.seen[sb.baseline_id]
    expected_sha = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    assert base["snapshot_sha"] == expected_sha                  # baseline unchanged after all branches ran
    assert base["snapshot_mode"] & 0o222 == 0                   # baseline snapshot is read-only
    assert base["files"] == ["labels.json", "rewind_sim.py", "snapshot.json"]  # no branch wrote into the baseline
    dirs = {sb.seen[e]["dir"] for e in envs} | {base["dir"]}
    assert len(dirs) == 5
    for env in envs:
        seen = sb.seen[env]
        assert seen["snapshot_ino"] != base["snapshot_ino"]      # a copy, not a hard link to the baseline
        assert seen["plan"]["plan_id"] == sb.fork_of[env]         # each branch only ever saw its own plan
        assert "result.json" in seen["files"]
        if sb.fork_of[env] == "PLAN-ROGUE":
            assert seen["snapshot_sha"] != expected_sha
        else:
            assert seen["snapshot_sha"] == expected_sha and seen["snapshot_mode"] & 0o222 == 0

    for pid in (plans[k]["plan_id"] for k in "ABC"):
        assert by_plan[pid]["result"]["base_snapshot_hash"] == base_hash
    rogue = by_plan["PLAN-ROGUE"]["result"]
    assert rogue["base_snapshot_hash"] != base_hash
    # a branch that worked from a different baseline cannot pass the trusted re-validation
    res = sim_service.authoritative_validate(snapshot, plans["B"], by_plan["PLAN-ROGUE"])
    assert res["verdict"] == "FAIL" and _check(res["validation_results"], "SANDBOX_RESULT_MATCHES")["passed"] is False
    assert all(not (SANDBOX_ROOT / e).exists() for e in envs + [sb.baseline_id])  # cleaned up


# ------------------------------------------------------------------------------------------- strategy verdicts
def test_naive_repair_fails(flow):
    inc, plans, _ = _pending(flow)
    a = plans["A"]
    assert a["strategy_class"] == "naive" and [o["type"] for o in a["operations"]] == ["APPLY_PAYMENT"]
    assert a["verdict"] == "FAIL" and a["status"] == "REJECTED" and a["policy_decision"] == "DENY"
    assert {"PAYMENT_NOT_OVERALLOCATED", "UNAPPLIED_CASH_NON_NEGATIVE", "CONTRADICTION_RESOLVED"} <= set(a["failed_checks"])
    assert a["diff"]["payment_allocated_after_cents"] == 2 * USD60K
    assert a["hard_failures"] == len(a["failed_checks"]) >= 3


def test_compensating_plan_passes(flow):
    inc, plans, _ = _pending(flow)
    b = plans["B"]
    assert b["strategy_class"] == "compensating"
    assert [o["type"] for o in b["operations"]] == ["REVERSE_ALLOCATION", "APPLY_PAYMENT", "CANCEL_PENDING_REMINDER",
                                                    "RECALCULATE_FORECAST"]
    assert b["verdict"] == "PASS" and b["hard_failures"] == 0 and b["failed_checks"] == []
    assert all(r["passed"] for r in b["validation_results"] if r["severity"] == "HARD")
    assert _check(b["validation_results"], "SANDBOX_RESULT_MATCHES")["passed"] is True
    d = b["diff"]
    inv = {i["invoice_id"]: i for i in d["invoices"]}
    assert inv["INV-1042"]["before"] == {"outstanding_amount_cents": 0, "status": "PAID"}
    assert inv["INV-1042"]["after"] == {"outstanding_amount_cents": USD60K, "status": "OPEN"}
    assert inv["INV-1047"]["before"] == {"outstanding_amount_cents": USD60K, "status": "OVERDUE"}
    assert inv["INV-1047"]["after"] == {"outstanding_amount_cents": 0, "status": "PAID"}
    assert (d["cash_before_cents"], d["cash_after_cents"], d["ar_before_cents"], d["ar_after_cents"]) == (USD60K,) * 4
    assert (d["unapplied_before_cents"], d["unapplied_after_cents"], d["payment_allocated_after_cents"]) == (0, 0, USD60K)
    assert [c["after"] for c in d["collections"]] == ["CANCELED"]
    assert d["forecast_before_weighted_cents"] == 4_200_000 and d["forecast_after_weighted_cents"] == 5_700_000
    assert d["external_cash_movement_cents"] == 0
    assert b["estimated_cost_cents"] < plans["C"]["estimated_cost_cents"]


@pytest.mark.parametrize("tenant", ["acme", "borealis"])
def test_refund_strategy_is_review_and_requires_approval(flow, tenant):
    inc = flow.run(tenant)
    c = flow.plans(tenant, inc["incident_id"])["C"]
    assert c["strategy_class"] == "cash" and "PROPOSE_REFUND" in [o["type"] for o in c["operations"]]
    assert c["verdict"] == "REVIEW" and c["hard_failures"] == 0
    assert c["requires_approval"] is True and c["policy_decision"] == "REQUIRE_APPROVAL"
    chk = _check(c["validation_results"], "NO_UNAUTHORIZED_CASH_MOVEMENT")
    assert chk["passed"] is False and chk["severity"] == "APPROVAL"
    assert c["diff"]["external_cash_movement_cents"] == USD60K
    assert (c["diff"]["cash_before_cents"], c["diff"]["cash_after_cents"]) == (USD60K, 0)
    assert c["status"] == "NOT_SELECTED"  # never chosen over the cheaper compensating correction


# ------------------------------------------------------------------------------------------- stale state
def test_stale_plan_cannot_be_committed(flow, db):
    inc, plans, _ = _pending(flow)
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": plans["B"]["plan_id"]})
    ledger.bump_state_version("borealis")  # someone else changed the books after planning
    before = flow.counts("borealis")
    with pytest.raises(ledger.StaleStateError):
        ledger.commit_plan("borealis", inc, plan)
    assert flow.counts("borealis") == before


def test_stale_plan_after_approval_ends_in_stale_state(flow, db):
    inc, plans, _ = _pending(flow)
    ledger.bump_state_version("borealis")
    before = flow.counts("borealis")
    out = flow.approve("borealis", inc["approval_id"])
    assert out["incident"]["status"] == "STALE_STATE"
    assert "state version" in flow.incident("borealis", inc["incident_id"])["error"]
    assert flow.counts("borealis") == before
    assert db.invoices.find_one({"tenant_id": "borealis", "invoice_id": "INV-1047"})["outstanding_amount_cents"] == USD60K
    assert db.approvals.find_one({"tenant_id": "borealis", "approval_id": inc["approval_id"]})["status"] != "CONSUMED"


def test_unversioned_state_drift_is_detected_by_snapshot_hash(flow, db):
    inc, plans, _ = _pending(flow)
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": plans["B"]["plan_id"]})
    db.collection_actions.update_one({"tenant_id": "borealis", "invoice_id": "INV-1047"}, {"$set": {"status": "SENT"}})
    with pytest.raises(ledger.StaleStateError, match="snapshot hash"):
        ledger.commit_plan("borealis", inc, plan)
    assert db.recovery_executions.count_documents({"tenant_id": "borealis"}) == 0


def test_concurrent_change_during_simulation_ends_in_stale_state(flow, db, monkeypatch):
    inc = flow.detect("acme")
    real = sim_service.run_in_sandboxes

    def run_and_interfere(*a, **kw):
        out = real(*a, **kw)
        ledger.bump_state_version("acme")  # concurrent writer while branches were running
        return out

    monkeypatch.setattr(sim_service, "run_in_sandboxes", run_and_interfere)
    before = flow.counts("acme")
    out = recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    assert out["status"] == "STALE_STATE"
    assert flow.counts("acme")["journal_entries"] == before["journal_entries"]
    assert db.recovery_executions.count_documents({"tenant_id": "acme"}) == 0


# ------------------------------------------------------------------------------------------- never trust the sandbox
def test_sandbox_result_hash_mismatch_is_rejected(flow, db):
    inc, plans, snapshot = _pending(flow)
    b = plans["B"]
    honest = sim.simulate(snapshot, sim_service.sandbox_payload(b))
    ok = sim_service.authoritative_validate(snapshot, b, {"result": honest})
    assert ok["verdict"] == "PASS" and ok["authoritative_check"]["result_hash_match"] is True

    for field, value in (("result_state_hash", "0" * 64), ("base_snapshot_hash", "f" * 64)):
        forged = dict(copy.deepcopy(honest), **{field: value})
        res = sim_service.authoritative_validate(snapshot, b, {"result": forged})
        assert res["verdict"] == "FAIL" and res["hard_failures"] >= 1
        assert res["validation_results"][0]["code"] == "SANDBOX_RESULT_MATCHES"
        assert res["validation_results"][0]["passed"] is False
        assert res["authoritative_check"]["result_hash_match"] is False

    # a sandbox that claims the naive plan passed (by replaying B's result) is still rejected
    lie = sim_service.authoritative_validate(snapshot, plans["A"], {"result": dict(honest, verdict="PASS")})
    assert lie["verdict"] == "FAIL" and lie["sandbox_verdict"] == "PASS"
    missing = sim_service.authoritative_validate(snapshot, b, {"result": None, "error": "boom"})
    assert missing["verdict"] == "FAIL" and missing["validation_results"][0]["code"] == "SANDBOX_EXECUTION"

    # the commit path re-checks the recorded sandbox hash inside the transaction
    plan = db.recovery_plans.find_one({"tenant_id": "borealis", "plan_id": b["plan_id"]})
    plan["result_state_hash"] = "0" * 64
    before = flow.counts("borealis")
    with pytest.raises(ledger.CommitRejected, match="sandbox result hash"):
        ledger.commit_plan("borealis", inc, plan)
    assert flow.counts("borealis") == before


def test_unknown_operation_type_is_rejected(flow, db):
    inc, plans, snapshot = _pending(flow)
    ops = [{"type": "WIRE_TRANSFER", "payment_id": "PAY-9001", "amount_cents": USD60K, "to": "attacker"}]
    res = sim.simulate(snapshot, {"incident_id": inc["incident_id"], "operations": ops})
    chk = _check(res["validation_results"], "OPERATIONS_EXECUTABLE")
    assert chk["passed"] is False and "WIRE_TRANSFER" in chk["detail"] and "allowlist" in chk["detail"]
    assert res["verdict"] == "FAIL" and res["executed_operations"][0]["status"] == "REJECTED"
    assert res["delta"]["new_journal_entries"] == [] and res["diff"]["external_cash_movement_cents"] == 0

    clean, problems = recovery_planner.normalise_ops(ops + [{"type": "RECALCULATE_FORECAST"}])
    assert clean == [{"type": "RECALCULATE_FORECAST"}] and any("WIRE_TRANSFER" in p for p in problems)

    # a hand-crafted plan that bypasses the planner is still refused at commit time
    b = plans["B"]
    forged = {"plan_id": "PLAN-FORGED", "operations": ops, "base_state_version": b["base_state_version"],
              "base_snapshot_hash": b["base_snapshot_hash"], "snapshot_context": b["snapshot_context"],
              "plan_hash": sim.plan_hash("borealis", inc["incident_id"], b["base_snapshot_hash"], ops)}
    before = flow.counts("borealis")
    with pytest.raises(ledger.CommitRejected, match="OPERATIONS_EXECUTABLE"):
        ledger.commit_plan("borealis", inc, forged)
    assert flow.counts("borealis") == before


# ------------------------------------------------------------------------------------------- standalone simulator
def test_simulator_runs_as_standalone_script(flow, tmp_path):
    inc, plans, snapshot = _pending(flow)
    tree = ast.parse(SIM_PATH.read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
               {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported - set(sys.stdlib_module_names)

    shutil.copy(SIM_PATH, tmp_path / "rewind_sim.py")  # no `app` package anywhere near it
    (tmp_path / "snapshot.json").write_text(json.dumps(snapshot))
    payload = sim_service.sandbox_payload(plans["B"])
    (tmp_path / "plan.json").write_text(json.dumps(payload))
    python3 = shutil.which("python3") or sys.executable
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", str(tmp_path))}
    env.update({k: v for k, v in os.environ.items() if k.startswith("PYENV")})
    proc = subprocess.run([python3, "rewind_sim.py", "snapshot.json", "plan.json"], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert proc.stdout.strip().count("\n") == 0  # a single JSON document on stdout
    assert out["ok"] is True and out["verdict"] == "PASS" and out["sim_version"] == sim.SIM_VERSION
    assert out["base_snapshot_hash"] == sim.snapshot_hash(snapshot)
    in_process = sim.simulate(snapshot, payload)
    assert out["result_state_hash"] == in_process["result_state_hash"] == plans["B"]["result_state_hash"]

    usage = subprocess.run([python3, "rewind_sim.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert usage.returncode == 2 and "usage" in usage.stderr
