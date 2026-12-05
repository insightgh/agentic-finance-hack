"""Sandbox branch execution + authoritative validation of candidate plans."""
from __future__ import annotations

import logging
from pathlib import Path

from app.integrations import providers
from app.integrations.local_providers import LocalSubprocessSandboxProvider
from app.integrations.mongodb_adapter import get_db, utcnow
from app.sim import rewind_sim as sim
from app.services import events

log = logging.getLogger("rewind.simulator")
SIM_SOURCE = (Path(__file__).resolve().parents[1] / "sim" / "rewind_sim.py").read_text()


def sandbox_payload(plan: dict) -> dict:
    """What a sandbox branch receives: operations only — no credentials, no database handles."""
    return {"plan_id": plan["plan_id"], "incident_id": plan["incident_id"], "operations": plan["operations"],
            "plan_hash": plan["plan_hash"]}


def run_in_sandboxes(tenant_id: str, incident_id: str, snapshot: dict, plans: list[dict]) -> dict:
    sb = providers.sandbox()
    payloads = [sandbox_payload(p) for p in plans]
    labels = {"tenant": tenant_id, "incident": incident_id.lower()}
    try:
        run = sb.run_branches(snapshot, SIM_SOURCE, payloads, labels)
    except Exception as e:  # noqa: BLE001
        if isinstance(sb, LocalSubprocessSandboxProvider):
            raise
        err = f"{type(e).__name__}: {str(e)[:300]}"
        log.warning("sandbox provider %s failed: %s — falling back to LOCAL subprocess", sb.name, err)
        events.emit(tenant_id, f"{sb.name} sandbox run failed — falling back to LOCAL subprocess branches",
                    incident_id=incident_id, stage="SIMULATING", type="sandbox_fallback", level="error", detail=err)
        run = LocalSubprocessSandboxProvider(reason=f"{sb.name} failed during this run").run_branches(snapshot, SIM_SOURCE, payloads, labels)
        run["fallback_from"] = {"provider": sb.name, "error": err}
    get_db().sandbox_runs.insert_one({"tenant_id": tenant_id, "incident_id": incident_id, "provider": run["provider"],
                                      "mode": run["mode"], "baseline_id": run["baseline_id"],
                                      "branches": [{k: b.get(k) for k in ("plan_id", "environment_id", "exit_code", "duration_ms", "error")}
                                                   for b in run["branches"]],
                                      "total_ms": run.get("total_ms"), "created_at": utcnow(),
                                      "fallback_from": run.get("fallback_from")})
    return run


def authoritative_validate(snapshot: dict, plan: dict, branch: dict | None) -> dict:
    """Never trust the sandbox: re-execute with the trusted simulator and compare result hashes."""
    res = sim.simulate(snapshot, sandbox_payload(plan))
    sandbox_res = (branch or {}).get("result") or {}
    match = bool(sandbox_res) and sandbox_res.get("result_state_hash") == res.get("result_state_hash") \
        and sandbox_res.get("base_snapshot_hash") == res.get("base_snapshot_hash")
    if not sandbox_res:
        res["validation_results"].insert(0, {"code": "SANDBOX_EXECUTION", "description": "Plan executed in its isolated branch",
                                             "passed": False, "severity": "HARD",
                                             "detail": (branch or {}).get("error") or "no branch result"})
        res["hard_failures"] += 1
        res["verdict"] = "FAIL"
    elif not match:
        res["validation_results"].insert(0, {"code": "SANDBOX_RESULT_MATCHES", "description": "Sandbox result equals authoritative re-execution",
                                             "passed": False, "severity": "HARD",
                                             "detail": f"sandbox {sandbox_res.get('result_state_hash', '')[:12]} != authoritative {res['result_state_hash'][:12]}"})
        res["hard_failures"] += 1
        res["verdict"] = "FAIL"
    else:
        res["validation_results"].insert(0, {"code": "SANDBOX_RESULT_MATCHES", "description": "Sandbox result equals authoritative re-execution",
                                             "passed": True, "severity": "HARD",
                                             "detail": f"result hash {res['result_state_hash'][:12]} reproduced by trusted backend"})
    res["sandbox_verdict"] = sandbox_res.get("verdict")
    res["authoritative_check"] = {"reexecuted": True, "result_hash_match": match,
                                  "sandbox_result_state_hash": sandbox_res.get("result_state_hash")}
    return res
