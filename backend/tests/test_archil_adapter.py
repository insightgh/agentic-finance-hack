"""Tests for the LIVE Archil sandbox adapter.

Offline tests use (a) a fake SDK client that records call order, and (b) the REAL archil SDK over an
httpx.MockTransport control plane (REST paths only: list/get/stop/pause/fork/delete).
The live smoke test is marked `live` and skipped unless ARCHIL_API_KEY and ARCHIL_REGION are configured.

Run:  cd backend && ../.venv/bin/python -m pytest tests/test_archil_adapter.py -q
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from archil import SandboxProcessResult
from archil.errors import ArchilApiError

from app.config import Settings
from app.integrations import archil_adapter as aa
from app.integrations.base import ProviderError
from app.sim import rewind_sim

SIM_PATH = Path(rewind_sim.__file__)
ARCHIL_KEY = "key-ARCHIL-SECRET-1234567890"
SECRETS = {
    "archil": ARCHIL_KEY,
    "mongo": "MONGO-SECRET-456",
    "gemini": "GEMINI-SECRET-789",
    "cognee": "COGNEE-SECRET-000",
}
_REAL_ARCHIL = aa.Archil


def make_settings(**over) -> Settings:
    base = dict(
        archil_api_key=ARCHIL_KEY, archil_region="aws-us-east-1", archil_base_url="",
        mongodb_uri=f"mongodb://rewind:{SECRETS['mongo']}@127.0.0.1:27017/rewind",
        gemini_api_key=SECRETS["gemini"], cognee_api_key=SECRETS["cognee"], sandbox_timeout_s=30.0,
    )
    base.update(over)
    return Settings(_env_file=None, **base)


def make_snapshot() -> dict:
    snap = {"schema": rewind_sim.SNAPSHOT_SCHEMA, "tenant_id": "acme", "currency": "USD", "as_of": "2026-12-05",
            "invoices": [], "payments": [], "allocations": [], "journal_entries": [], "collection_actions": [],
            "context": {}}
    snap["forecast"] = rewind_sim.compute_forecast([], "2026-12-05")
    return snap


def make_plans() -> list[dict]:
    return [
        {"plan_id": "PLAN-A", "incident_id": "INC-1", "label": "A", "operations": []},
        {"plan_id": "PLAN-B", "incident_id": "INC-1", "label": "B", "operations": [{"type": "RECALCULATE_FORECAST"}]},
        {"plan_id": "PLAN-C", "incident_id": "INC-1", "label": "C", "operations": [{"type": "BOGUS_OP"}]},
    ]


def comparable(result: dict) -> dict:
    return {k: v for k, v in result.items() if k != "duration_ms"}


# ---------------------------------------------------------------------------------------------
# Fake SDK (same surface as archil 0.26.0's blocking Archil / Sandboxes / Sandbox / SandboxFiles)
# ---------------------------------------------------------------------------------------------
class FakeState:
    def __init__(self, name, labels, image, parent=None, fs=None, created_at=None, status="running"):
        self.id = str(uuid.uuid4())
        self.name = name or f"rand-{uuid.uuid4().hex[:6]}"
        self.labels = dict(labels or {})
        self.base_image = image
        self.status = status
        self.parent = parent
        self.fs = dict(fs or {})
        self.created_at = created_at or datetime.now(timezone.utc)


class FakeWorld:
    def __init__(self):
        self.lock = threading.Lock()
        self.events: list[tuple] = []
        self.states: dict[str, FakeState] = {}
        self.client_kwargs: list[dict] = []
        self.create_kwargs: list[dict] = []
        self.fork_kwargs: list[dict] = []
        self.exec_calls: list[dict] = []
        self.uploads: list[tuple] = []
        self.fork_barrier: threading.Barrier | None = None
        self.exec_hook = None
        self.delete_hook = None
        self.list_hook = None
        self.fork_hook = None
        self.create_hook = None
        self.active_forks = 0
        self.max_active_forks = 0

    def log(self, *ev):
        with self.lock:
            self.events.append(ev)

    def idx(self, ev) -> int:
        return self.events.index(ev)

    def of(self, kind):
        return [e for e in self.events if e[0] == kind]

    def add(self, state: FakeState) -> FakeState:
        with self.lock:
            self.states[state.id] = state
        return state


def _run_sim_in_dir(st: FakeState) -> SandboxProcessResult:
    """Execute the uploaded rewind_sim.py for real, from the files 'inside' the fake sandbox."""
    with tempfile.TemporaryDirectory() as d:
        for path, content in st.fs.items():
            if path.startswith("/work/"):
                (Path(d) / path[len("/work/"):]).write_text(content)
        r = subprocess.run([sys.executable, "rewind_sim.py", "snapshot.json", "plan.json", "result.json"],
                           cwd=d, capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
        out = Path(d) / "result.json"
        if out.exists():
            st.fs["/work/result.json"] = out.read_text()
    return SandboxProcessResult("completed", r.stdout, r.stderr, r.returncode)


class FakeFiles:
    def __init__(self, world, state):
        self._w, self._s = world, state

    def upload_file(self, local_path, remote_path, *, mode=None):
        if self._s.status != "running":
            raise ArchilApiError("sandbox is not running", 409, "sandbox_not_running")
        content = Path(local_path).read_text()
        self._s.fs[remote_path] = content
        self._w.uploads.append((self._s.id, remote_path, content, mode))
        self._w.log("upload", self._s.id, remote_path)


class FakeSandbox:
    def __init__(self, world: FakeWorld, state: FakeState):
        self._w, self._s = world, state
        self.files = FakeFiles(world, state)

    id = property(lambda self: self._s.id)
    name = property(lambda self: self._s.name)
    status = property(lambda self: self._s.status)
    labels = property(lambda self: dict(self._s.labels))
    base_image = property(lambda self: self._s.base_image)
    created_at = property(lambda self: self._s.created_at)

    def exec(self, command, *, cwd=None, terminal=False, env=None, timeout_seconds=None, on_output=None,
             collect_output=True):
        self._w.exec_calls.append({"id": self.id, "command": command, "cwd": cwd, "env": env,
                                   "timeout_seconds": timeout_seconds})
        self._w.log("exec", self.id, command)
        if self._s.status != "running":
            raise ArchilApiError("sandbox is not running", 409, "sandbox_not_running")
        if self._w.exec_hook is not None:
            r = self._w.exec_hook(self._s, command)
            if r is not None:
                return r
        if command == aa.PY_VERSION_COMMAND:
            return SandboxProcessResult("completed", "3.13.1\n", "", 0)
        if command == aa.SIM_COMMAND:
            assert cwd == "/work"
            return _run_sim_in_dir(self._s)
        if command.startswith("cat "):
            path = command.split()[1]
            if path in self._s.fs:
                return SandboxProcessResult("completed", self._s.fs[path], "", 0)
            return SandboxProcessResult("completed", "", "No such file", 1)
        return SandboxProcessResult("completed", "", f"unknown command {command}", 127)

    def stop(self, *, wait=True):
        self._w.log("stop", self.id)
        if self._s.status == "deleted":
            raise ArchilApiError("not found", 404, "sandbox_not_found")
        self._s.status = "stopped"
        return FakeSandbox(self._w, self._s)

    def fork(self, *, name=None, labels=None, wait=True):
        w = self._w
        w.fork_kwargs.append({"source": self.id, "name": name, "labels": labels})
        w.log("fork_start", self.id, self._s.status)
        with w.lock:
            w.active_forks += 1
            w.max_active_forks = max(w.max_active_forks, w.active_forks)
        try:
            if w.fork_barrier is not None:
                w.fork_barrier.wait()  # only passes if every fork is in flight at the same time
            if w.fork_hook is not None:
                w.fork_hook(self._s, name)
            child = w.add(FakeState(name, labels if labels is not None else self._s.labels, self._s.base_image,
                                    parent=self.id, fs=self._s.fs))
            w.log("fork", self.id, child.id)
            return FakeSandbox(w, child)
        finally:
            with w.lock:
                w.active_forks -= 1

    def delete(self):
        w = self._w
        w.log("delete_attempt", self.id)
        if w.delete_hook is not None:
            w.delete_hook(self._s)
        if self._s.status == "deleted":
            raise ArchilApiError("not found", 404, "sandbox_not_found")
        if self._s.status not in ("stopped", "exited", "failed"):
            raise ArchilApiError("sandbox must be stopped", 409, "sandbox_not_stopped")
        if any(c.parent == self.id and c.status != "deleted" for c in list(w.states.values())):
            raise ArchilApiError("sandbox has forks", 409, "sandbox_has_forks")
        self._s.status = "deleted"
        w.log("delete", self.id)


class FakeSandboxes:
    def __init__(self, world):
        self._w = world

    def create(self, **kw):
        self._w.create_kwargs.append(kw)
        if self._w.create_hook is not None:
            self._w.create_hook(kw)
        st = self._w.add(FakeState(kw.get("name"), kw.get("labels"), kw.get("base_image") or "node:24-bookworm"))
        self._w.log("create", st.id)
        return FakeSandbox(self._w, st)

    def list(self, *, disk=None, labels=None, name=None, name_prefix=None):
        self._w.log("list", dict(labels or {}))
        if self._w.list_hook is not None:
            self._w.list_hook()
        return [FakeSandbox(self._w, s) for s in list(self._w.states.values())
                if s.status != "deleted" and all(s.labels.get(k) == v for k, v in (labels or {}).items())]

    def get(self, id):
        st = self._w.states.get(id)
        if st is None or st.status == "deleted":
            raise ArchilApiError("not found", 404, "sandbox_not_found")
        return FakeSandbox(self._w, st)


class FakeArchil:
    def __init__(self, world, **kw):
        world.client_kwargs.append(kw)
        self.sandboxes = FakeSandboxes(world)


@pytest.fixture(autouse=True)
def _no_archil_env(monkeypatch):
    monkeypatch.delenv("ARCHIL_API_KEY", raising=False)
    monkeypatch.delenv("ARCHIL_REGION", raising=False)
    monkeypatch.delenv("ARCHIL_BASE_IMAGE", raising=False)


@pytest.fixture
def world(monkeypatch):
    w = FakeWorld()
    monkeypatch.setattr(aa, "Archil", lambda **kw: FakeArchil(w, **kw))
    return w


@pytest.fixture
def provider(world):
    p = aa.ArchilSandboxProvider(make_settings())
    p.cleanup_timeout_s = 10
    return p


def _run(provider, world, plans=None, labels=None):
    out = provider.run_branches(make_snapshot(), SIM_PATH.read_text(), plans or make_plans(),
                                labels or {"tenant_id": "acme", "incident_id": "INC-1"})
    if provider._sweep_future is not None:  # background leak sweep: wait so event assertions are stable
        provider._sweep_future.result(timeout=10)
    return out


def _created_baseline_id(world) -> str:
    assert len(world.of("create")) == 1
    return world.of("create")[0][1]


# ---------------------------------------------------------------------------------------------
# construction / health
# ---------------------------------------------------------------------------------------------
def test_construction_is_cheap_lazy_and_does_not_touch_env(world):
    t0 = time.perf_counter()
    p = aa.ArchilSandboxProvider(make_settings())
    assert time.perf_counter() - t0 < 1.0
    assert world.client_kwargs == []  # no client, no network until first use
    assert p.name == "archil"
    assert "ARCHIL_API_KEY" not in os.environ and "ARCHIL_REGION" not in os.environ


@pytest.mark.parametrize("region", ["gcp-us-central1", "mars-north-1"])
def test_region_without_sandboxes_is_rejected_at_construction(world, region):
    with pytest.raises(ProviderError):
        aa.ArchilSandboxProvider(make_settings(archil_region=region))


def test_unconfigured_reports_unconfigured_and_never_calls_sdk(world):
    p = aa.ArchilSandboxProvider(make_settings(archil_api_key=""))
    h = p.health_check()
    assert h == {"name": "archil", "mode": "UNCONFIGURED", "target": "Archil sandboxes (aws-us-east-1)",
                 "detail": "set ARCHIL_API_KEY and ARCHIL_REGION"}
    with pytest.raises(ProviderError):
        p.run_branches(make_snapshot(), "", make_plans(), {})
    assert world.client_kwargs == [] and world.events == []


def test_health_is_not_live_when_the_real_call_fails(world, provider):
    def deny():
        raise ArchilApiError(f"invalid api key {ARCHIL_KEY}", 401, "unauthorized")

    world.list_hook = deny
    h = provider.health_check()
    assert h["mode"] == "ERROR"
    assert "401" in h["detail"] and "unauthorized" in h["detail"]
    assert ARCHIL_KEY not in json.dumps(h)  # key redacted even if the server echoes it
    assert provider.mode == "ERROR"


def test_health_live_only_after_successful_probe_then_cached(world, provider):
    assert world.of("list") == []
    h = provider.health_check()
    assert h["mode"] == "LIVE" and h["name"] == "archil" and h["target"] == "Archil sandboxes (aws-us-east-1)"
    assert world.of("list") == [("list", {"app": "rewind"})]
    # credentials were passed explicitly to the client constructor, never via os.environ
    assert world.client_kwargs[0]["api_key"] == ARCHIL_KEY and world.client_kwargs[0]["region"] == "aws-us-east-1"
    assert "ARCHIL_API_KEY" not in os.environ
    assert provider.health_check()["mode"] == "LIVE"
    assert len(world.of("list")) == 1  # cached for 60s
    assert ARCHIL_KEY not in json.dumps(h)


def test_health_probe_is_bounded_and_not_live_while_pending(world, provider):
    gate = threading.Event()
    world.list_hook = lambda: gate.wait(5)
    provider.health_probe_timeout_s = 0.2
    t0 = time.perf_counter()
    h = provider.health_check()
    assert time.perf_counter() - t0 < 1.5
    assert h["mode"] == "ERROR" and "did not answer" in h["detail"]
    gate.set()
    provider._probe_future.result(timeout=5)
    assert provider.health_check()["mode"] == "LIVE"  # the real call finished: now LIVE


# ---------------------------------------------------------------------------------------------
# run_branches (real branching)
# ---------------------------------------------------------------------------------------------
def test_run_branches_freezes_baseline_forks_concurrently_and_cleans_up(world, provider):
    world.fork_barrier = threading.Barrier(3, timeout=5)
    plans = make_plans()
    out = _run(provider, world, plans)

    assert out["provider"] == "archil" and out["mode"] == "LIVE"
    baseline_id = _created_baseline_id(world)
    assert out["baseline_id"] == baseline_id

    # baseline params: image, size, TTLs, safety-net delete, labels; never `env`
    kw = world.create_kwargs[0]
    assert kw["base_image"] == "python:3.13" and kw["vcpu_count"] == 1 and kw["mem_size_mib"] == 1024
    assert kw["max_ttl_seconds"] == 900 and kw["idle_ttl_seconds"] == 300 and kw["on_timeout"] == "delete"
    assert kw["labels"]["app"] == "rewind" and kw["labels"]["rewind-role"] == "baseline"
    assert kw["labels"]["tenant_id"] == "acme" and kw["labels"]["incident_id"] == "inc-1"
    assert "env" not in kw and kw["wait"] is True

    # files staged into /work on the baseline before it is frozen
    base_uploads = [(p, m) for sid, p, _, m in world.uploads if sid == baseline_id]
    assert base_uploads == [("/work/snapshot.json", 0o444), ("/work/rewind_sim.py", 0o755)]
    assert out["baseline"]["python_version"] == "3.13.1" and "3.13.1" in out["baseline_detail"]

    # baseline stopped BEFORE any fork; every fork taken from the stopped baseline
    stop_idx = world.idx(("stop", baseline_id))
    fork_starts = world.of("fork_start")
    assert len(fork_starts) == len(plans)
    assert all(e == ("fork_start", baseline_id, "stopped") for e in fork_starts)
    assert all(world.idx(e) > stop_idx for e in fork_starts)
    # concurrent: the barrier only releases when all 3 forks are in flight together
    assert world.max_active_forks == 3

    # one fork per plan; ids are exactly the SDK's
    fork_ids = [child for _, parent, child in world.of("fork")]
    assert len(set(fork_ids)) == 3
    assert [b["plan_id"] for b in out["branches"]] == ["PLAN-A", "PLAN-B", "PLAN-C"]
    assert sorted(b["environment_id"] for b in out["branches"]) == sorted(fork_ids)
    for b in out["branches"]:
        assert world.states[b["environment_id"]].parent == baseline_id
        assert b["fork_ms"] is not None and b["exec_ms"] is not None and b["duration_ms"] is not None

    # each branch ran the simulator with plan.json in its own fork; results parsed from stdout
    snap = make_snapshot()
    for plan, b in zip(plans, out["branches"]):
        assert b["error"] is None and b["exit_code"] == 0 and b["status"] == "completed"
        assert comparable(b["result"]) == comparable(rewind_sim.simulate(snap, plan))
        fork_upload = [(p, json.loads(c)) for sid, p, c, _ in world.uploads if sid == b["environment_id"]]
        assert fork_upload == [("/work/plan.json", plan)]
    verdicts = {b["plan_id"]: b["result"]["verdict"] for b in out["branches"]}
    assert verdicts == {"PLAN-A": "PASS", "PLAN-B": "PASS", "PLAN-C": "FAIL"}
    sims = [c for c in world.exec_calls if c["command"] == aa.SIM_COMMAND]
    assert len(sims) == 3 and all(c["cwd"] == "/work" and c["timeout_seconds"] == 30 and c["env"] is None
                                  for c in sims)
    for f in world.fork_kwargs:
        assert f["labels"]["app"] == "rewind" and f["labels"]["rewind-role"] == "fork"
        assert f["labels"]["rewind-parent"] == baseline_id

    # cleanup: everything deleted, forks strictly before the baseline
    assert out["cleanup_errors"] == []
    assert all(s.status == "deleted" for s in world.states.values())
    base_del = world.idx(("delete", baseline_id))
    assert all(world.idx(("delete", fid)) < base_del for fid in fork_ids)
    assert provider._sandboxes == {}
    assert provider.health_check()["mode"] == "LIVE"


def test_no_credentials_ever_reach_a_sandbox_or_the_result(world, provider):
    out = _run(provider, world)
    recorded = json.dumps([world.create_kwargs, world.fork_kwargs, world.exec_calls,
                           [(sid, p, c) for sid, p, c, _ in world.uploads], out], default=str)
    for secret in SECRETS.values():
        assert secret not in recorded
    assert all("env" not in kw for kw in world.create_kwargs)
    assert all(c["env"] is None for c in world.exec_calls)
    # the Archil key goes only to the client constructor
    assert world.client_kwargs == [{"api_key": ARCHIL_KEY, "region": "aws-us-east-1", "base_url": None,
                                    "timeout": provider.request_timeout_s}]
    assert "ARCHIL_API_KEY" not in os.environ


def test_exec_exception_is_reported_per_branch_and_cleanup_order_holds(world, provider):
    def boom(st, command):
        if command == aa.SIM_COMMAND and '"PLAN-B"' in st.fs.get("/work/plan.json", ""):
            raise ArchilApiError("process connection lost", 502, "bad_gateway")
        return None

    world.exec_hook = boom
    out = _run(provider, world)
    by_plan = {b["plan_id"]: b for b in out["branches"]}
    b = by_plan["PLAN-B"]
    assert b["result"] is None and "ArchilApiError" in b["error"] and "502" in b["error"]
    assert b["environment_id"] in world.states  # the real fork id, still reported
    assert by_plan["PLAN-A"]["result"]["verdict"] == "PASS" and by_plan["PLAN-C"]["result"]["verdict"] == "FAIL"
    baseline_id = out["baseline_id"]
    fork_ids = [b["environment_id"] for b in out["branches"]]
    assert all(world.idx(("delete", f)) < world.idx(("delete", baseline_id)) for f in fork_ids)
    assert all(s.status == "deleted" for s in world.states.values())


def test_nonzero_exit_and_timeout_are_reported_honestly(world, provider):
    def hook(st, command):
        plan = st.fs.get("/work/plan.json", "")
        if command == aa.SIM_COMMAND and '"PLAN-A"' in plan:
            return SandboxProcessResult("completed", "", "Traceback: boom", 1)
        if command == aa.SIM_COMMAND and '"PLAN-B"' in plan:
            return SandboxProcessResult("timed_out", "", "", None, "timeout")
        return None

    world.exec_hook = hook
    out = _run(provider, world)
    by_plan = {b["plan_id"]: b for b in out["branches"]}
    a, b, c = by_plan["PLAN-A"], by_plan["PLAN-B"], by_plan["PLAN-C"]
    assert a["result"] is None and a["exit_code"] == 1 and "simulator exit 1" in a["error"] and "boom" in a["stderr"]
    assert b["result"] is None and b["exit_code"] is None and b["status"] == "timed_out" and "timed out" in b["error"]
    assert c["result"] is not None and c["error"] is None


def test_garbled_stdout_falls_back_to_result_json(world, provider):
    def hook(st, command):
        if command == aa.SIM_COMMAND:
            real = _run_sim_in_dir(st)
            return SandboxProcessResult("completed", "warning: noisy\n" + real.stdout[:20], "", 0)
        return None

    world.exec_hook = hook
    out = _run(provider, world, make_plans()[:1])
    b = out["branches"][0]
    assert b["error"] is None and b["result"]["verdict"] == "PASS"
    assert any(c["command"] == "cat /work/result.json" for c in world.exec_calls)


def test_cleanup_errors_are_recorded_not_raised(world, provider):
    victim: list[str] = []

    def fail_one(st):
        if st.parent and not victim:
            victim.append(st.id)
        if victim and st.id == victim[0]:
            raise ArchilApiError("internal error", 500, "internal")

    world.delete_hook = fail_one
    out = _run(provider, world)
    assert all(b["result"] is not None for b in out["branches"])
    errs = out["cleanup_errors"]
    assert any(victim[0] in e and "500" in e for e in errs)
    # the baseline cannot be deleted while a fork survives; that is recorded too (not raised)
    assert any(out["baseline_id"] in e and "sandbox_has_forks" in e for e in errs)


def test_baseline_failure_raises_provider_error_and_deletes_the_half_built_baseline(world, provider):
    world.exec_hook = lambda st, cmd: (SandboxProcessResult("completed", "", "python3: not found", 127)
                                       if cmd == aa.PY_VERSION_COMMAND else None)
    with pytest.raises(ProviderError, match="python3 is not runnable"):
        _run(provider, world)
    baseline_id = _created_baseline_id(world)
    assert world.states[baseline_id].status == "deleted"
    assert world.of("fork_start") == []
    assert provider.health_check()["mode"] == "ERROR"


def test_create_failure_raises_and_health_is_error(world, provider):
    def no_capacity(kw):
        raise ArchilApiError("no capacity", 429, "no_capacity")

    world.create_hook = no_capacity
    with pytest.raises(ProviderError, match="429"):
        _run(provider, world)
    assert world.states == {}
    h = provider.health_check()
    assert h["mode"] == "ERROR" and "no_capacity" in h["detail"]


def test_all_forks_failing_raises_and_still_deletes_baseline(world, provider):
    def refuse(st, name):
        raise ArchilApiError("concurrency limit", 429, "sandbox_limit")

    world.fork_hook = refuse
    with pytest.raises(ProviderError, match="all 3 forks"):
        _run(provider, world)
    baseline_id = _created_baseline_id(world)
    assert world.states[baseline_id].status == "deleted"


def test_partial_fork_failure_keeps_the_other_branches(world, provider):
    calls = {"n": 0}

    def refuse_first(st, name):
        with world.lock:
            calls["n"] += 1
            first = calls["n"] == 1
        if first:
            raise ArchilApiError("concurrency limit", 429, "sandbox_limit")

    world.fork_hook = refuse_first
    out = _run(provider, world)
    failed = [b for b in out["branches"] if b["environment_id"] is None]
    assert len(failed) == 1 and "429" in failed[0]["error"] and failed[0]["result"] is None
    assert sum(1 for b in out["branches"] if b["result"] is not None) == 2
    assert all(s.status == "deleted" for s in world.states.values())


def test_fork_that_fails_to_boot_is_still_deleted_before_baseline(world, provider):
    """SandboxStartError carries the failed fork in `.latest`; it exists on Archil and blocks baseline delete."""
    from archil.errors import SandboxStartError

    failed: list[str] = []

    def boot_fails_once(st, name):
        with world.lock:
            first = not failed
            if first:
                child = FakeState(name, {"app": "rewind", "rewind-role": "fork"}, st.base_image, parent=st.id,
                                  status="failed")
                world.states[child.id] = child
                failed.append(child.id)
        if first:
            raise SandboxStartError(world.states[failed[0]])

    world.fork_hook = boot_fails_once
    out = _run(provider, world)
    bad = [b for b in out["branches"] if b.get("failed_fork_id")]
    assert len(bad) == 1 and bad[0]["failed_fork_id"] == failed[0] and bad[0]["environment_id"] is None
    assert "SandboxStartError" in bad[0]["error"]
    assert out["cleanup_errors"] == []
    assert world.states[failed[0]].status == "deleted"
    assert world.idx(("delete", failed[0])) < world.idx(("delete", out["baseline_id"]))


def test_cleanup_environment_is_idempotent(world, provider):
    provider.cleanup_environment(str(uuid.uuid4()))  # unknown / already deleted: 404 -> no error


def test_run_branches_starts_a_background_leak_sweep(world, provider):
    _run(provider, world)
    report = provider.last_sweep_report
    assert report is not None and "listed" in report and report["deleted"] == []
    assert ("list", {"app": "rewind"}) in world.events


def test_empty_plan_list_creates_nothing(world, provider):
    out = provider.run_branches(make_snapshot(), SIM_PATH.read_text(), [], {})
    assert out["branches"] == [] and out["baseline_id"] is None
    assert world.of("create") == []


# ---------------------------------------------------------------------------------------------
# sweep_leaked
# ---------------------------------------------------------------------------------------------
def test_sweep_deletes_old_rewind_sandboxes_forks_first(world, provider):
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    parent = world.add(FakeState("rewind-base-old", {"app": "rewind", "rewind-role": "baseline"}, "python:3.13",
                                 created_at=old, status="stopped"))
    fork = world.add(FakeState("rewind-old-b0", {"app": "rewind", "rewind-role": "fork"}, "python:3.13",
                               parent=parent.id, created_at=old))
    young = world.add(FakeState("rewind-base-new", {"app": "rewind", "rewind-role": "baseline"}, "python:3.13",
                                created_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
    foreign = world.add(FakeState("someone-else", {"app": "other"}, "python:3.13", created_at=old, status="stopped"))

    report = provider.sweep_leaked(max_age_s=1800)
    assert report["listed"] == 3 and report["skipped_young"] == 1 and report["errors"] == []
    assert report["deleted"] == [fork.id, parent.id]
    assert world.idx(("delete", fork.id)) < world.idx(("delete", parent.id))
    assert young.status == "running" and foreign.status == "stopped"


# ---------------------------------------------------------------------------------------------
# primitive interface
# ---------------------------------------------------------------------------------------------
def test_primitive_methods_round_trip(world, provider):
    snap, plan = make_snapshot(), make_plans()[1]
    base = provider.create_baseline(snap, SIM_PATH.read_text(), {"tenant_id": "acme"})
    bid = base["baseline_id"]
    assert bid == _created_baseline_id(world) and "python=3.13.1" in base["detail"]
    provider.finalize_baseline(bid)
    assert world.states[bid].status == "stopped"
    env = provider.fork_environment(bid, plan["plan_id"])
    eid = env["environment_id"]
    assert env["baseline_id"] == bid and world.states[eid].parent == bid
    assert world.of("fork") == [("fork", bid, eid)]
    ex = provider.execute_simulation(eid, plan)
    assert ex["exit_code"] == 0 and ex["status"] == "completed"
    res = provider.collect_result(eid)
    assert comparable(res) == comparable(rewind_sim.simulate(snap, plan))
    provider.cleanup_environment(bid)  # cleans the child fork first
    assert world.idx(("delete", eid)) < world.idx(("delete", bid))
    assert world.states[bid].status == "deleted" and world.states[eid].status == "deleted"


def test_helpers():
    assert aa._parse_json_stdout('{"a": 1}\n') == {"a": 1}
    assert aa._parse_json_stdout('noise\n{"a": 2}\n') == {"a": 2}
    assert aa._parse_json_stdout("not json") is None and aa._parse_json_stdout("") is None
    assert aa._label("PLAN-Ab_c/1 x") == "plan-ab_c-1-x"
    assert aa._label("") == "x" and len(aa._label("a" * 100)) == 63


# ---------------------------------------------------------------------------------------------
# REAL archil SDK against a mocked control plane (verifies our calls match the SDK's REST usage)
# ---------------------------------------------------------------------------------------------
class MockControlPlane:
    def __init__(self, key: str):
        self.key = key
        self.lock = threading.Lock()
        self.sandboxes: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.auth_headers: set[str] = set()

    def add(self, name, labels, status="running", age_s=0, parent=None) -> str:
        sid = str(uuid.uuid4())
        ts = (datetime.now(timezone.utc) - timedelta(seconds=age_s)).isoformat().replace("+00:00", "Z")
        self.sandboxes[sid] = {"sandbox_id": sid, "name": name, "status": status, "vcpu_count": 1,
                               "mem_size_mib": 1024, "max_ttl_seconds": 900, "idle_ttl_seconds": 300,
                               "on_timeout": "delete", "max_concurrent_execs": 32, "base_image": "python:3.13",
                               "created_at": ts, "last_active_at": ts, "labels": dict(labels), "_parent": parent}
        return sid

    @staticmethod
    def _pub(d):
        return {k: v for k, v in d.items() if not k.startswith("_")}

    def handler(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.auth_headers.add(request.headers.get("authorization", ""))
            method, path = request.method, request.url.path
            self.calls.append((method, path))

            def ok(data, status=200):
                return httpx.Response(status, json={"success": True, "data": data})

            def err(status, code, msg):
                return httpx.Response(status, json={"success": False, "error": msg, "code": code})

            if method == "GET" and path == "/api/sandboxes":
                want = dict(item.split("=", 1) for item in request.url.params.get_list("label"))
                items = [self._pub(s) for s in self.sandboxes.values()
                         if s["status"] != "deleted" and all(s["labels"].get(k) == v for k, v in want.items())]
                return ok({"sandboxes": items})
            m = re.fullmatch(r"/api/sandboxes/([^/]+)(?:/(\w+))?", path)
            if not m:
                return err(400, "unexpected", f"{method} {path}")
            sid, action = m.group(1), m.group(2)
            s = self.sandboxes.get(sid)
            if s is None or s["status"] == "deleted":
                return err(404, "sandbox_not_found", "sandbox not found")
            if method == "GET" and action is None:
                return ok(self._pub(s))
            if method == "POST" and action == "stop":
                s["status"], s["checkpoint"] = "stopped", f"ckpt-{sid[:8]}"
                return ok(self._pub(s))
            if method == "POST" and action == "pause":
                return ok(self._pub(s))  # stopped source: pause is a no-op 200
            if method == "POST" and action == "fork":
                body = json.loads(request.content or b"{}")
                assert request.url.params.get("wait") == "true"
                child = self.add(body.get("name") or "fork", body.get("labels", s["labels"]), parent=sid)
                return ok(self._pub(self.sandboxes[child]), 202)
            if method == "DELETE" and action is None:
                if s["status"] not in ("stopped", "exited", "failed"):
                    return err(409, "sandbox_not_stopped", "sandbox must be stopped")
                if any(c.get("_parent") == sid and c["status"] != "deleted" for c in self.sandboxes.values()):
                    return err(409, "sandbox_has_forks", "delete forks first")
                s["status"] = "deleted"
                return httpx.Response(204)
            return err(400, "unexpected", f"{method} {path}")


def test_real_sdk_health_sweep_fork_and_cleanup_over_mock_http(monkeypatch):
    key = "key-mock-SECRET-abcdef"
    cp = MockControlPlane(key)
    transport = httpx.MockTransport(cp.handler)
    monkeypatch.setattr(aa, "Archil", lambda **kw: _REAL_ARCHIL(**kw, _http_transport=transport))
    p = aa.ArchilSandboxProvider(make_settings(archil_api_key=key))

    parent = cp.add("rewind-base-old", {"app": "rewind", "rewind-role": "baseline"}, status="stopped", age_s=7200)
    fork = cp.add("rewind-old-b0", {"app": "rewind", "rewind-role": "fork"}, age_s=7000, parent=parent)
    young = cp.add("rewind-base-new", {"app": "rewind", "rewind-role": "baseline"}, age_s=60)
    foreign = cp.add("other", {"app": "other"}, status="stopped", age_s=9999)

    h = p.health_check()
    assert h["mode"] == "LIVE" and "3 sandbox(es)" in h["detail"], h
    assert cp.calls[0] == ("GET", "/api/sandboxes")

    report = p.sweep_leaked(max_age_s=1800)
    assert report["deleted"] == [fork, parent] and report["errors"] == []
    assert cp.calls.index(("DELETE", f"/api/sandboxes/{fork}")) < cp.calls.index(("DELETE", f"/api/sandboxes/{parent}"))
    assert cp.sandboxes[young]["status"] == "running" and cp.sandboxes[foreign]["status"] == "stopped"

    # primitives through the real SDK's REST paths: stop (freeze) -> fork -> cleanup (fork first)
    base = cp.add("rewind-base-x", {"app": "rewind", "rewind-role": "baseline"})
    p.finalize_baseline(base)
    assert cp.sandboxes[base]["status"] == "stopped"
    env = p.fork_environment(base, "PLAN-A")
    new_ids = [sid for sid, s in cp.sandboxes.items() if s.get("_parent") == base]
    assert env["environment_id"] == new_ids[0] and len(new_ids) == 1
    assert cp.sandboxes[new_ids[0]]["labels"]["rewind-role"] == "fork"
    p.cleanup_environment(base)
    child_del = cp.calls.index(("DELETE", f"/api/sandboxes/{new_ids[0]}"))
    assert child_del < cp.calls.index(("DELETE", f"/api/sandboxes/{base}"))
    assert cp.sandboxes[base]["status"] == "deleted"
    # auth went out as the explicit key (env var unset), never anything else
    assert cp.auth_headers == {f"Bearer {key}"}
    assert "ARCHIL_API_KEY" not in os.environ


def test_real_sdk_auth_error_maps_to_error_health(monkeypatch):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(401, json={"success": False, "error": "invalid api key", "code": "unauthorized"}))
    monkeypatch.setattr(aa, "Archil", lambda **kw: _REAL_ARCHIL(**kw, _http_transport=transport))
    p = aa.ArchilSandboxProvider(make_settings())
    h = p.health_check()
    assert h["mode"] == "ERROR" and "401" in h["detail"] and "unauthorized" in h["detail"]
    assert ARCHIL_KEY not in json.dumps(h)


# ---------------------------------------------------------------------------------------------
# LIVE smoke test (real Archil; needs ARCHIL_API_KEY + ARCHIL_REGION in the environment or .env)
# ---------------------------------------------------------------------------------------------
def _live_settings() -> Settings | None:
    try:
        s = Settings()
    except Exception:  # noqa: BLE001
        return None
    return s if (s.archil_api_key and s.archil_region) else None


@pytest.mark.live
@pytest.mark.skipif(_live_settings() is None,
                    reason="set ARCHIL_API_KEY and ARCHIL_REGION to run the live Archil smoke test")
def test_live_archil_smoke(monkeypatch):
    monkeypatch.setattr(aa, "Archil", _REAL_ARCHIL)
    p = aa.ArchilSandboxProvider(_live_settings())
    h = p.health_check()
    assert h["mode"] == "LIVE", h
    plans = make_plans()[:2]
    out = p.run_branches(make_snapshot(), SIM_PATH.read_text(), plans, {"tenant_id": "smoke"})
    assert out["provider"] == "archil" and out["mode"] == "LIVE"
    uuid.UUID(out["baseline_id"])
    assert len(out["branches"]) == 2
    for plan, b in zip(plans, out["branches"]):
        uuid.UUID(b["environment_id"])
        assert b["error"] is None, b
        assert comparable(b["result"]) == comparable(rewind_sim.simulate(make_snapshot(), plan))
    assert out["cleanup_errors"] == [], out["cleanup_errors"]
    left = p._get_client().sandboxes.list(labels={"rewind-run": out["run_id"]})
    assert all(s.status in ("deleting", "deleted") for s in left), left
