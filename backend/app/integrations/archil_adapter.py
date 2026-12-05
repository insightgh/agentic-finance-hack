"""LIVE Archil sandbox adapter: one baseline microVM, one copy-on-write fork per recovery plan.

Every SDK call below was checked against the installed ``archil==0.26.0`` package
(``site-packages/archil/_archil.py``, ``_sandboxes.py``, ``_sandbox.py``, ``_sandbox_files.py``,
``_models.py``, ``errors.py``) and docs/research/archil.md:

  Archil(api_key=, region=, base_url=, timeout=)              explicit credentials, no env mutation
  client.sandboxes.create(name=, base_image=, vcpu_count=, mem_size_mib=, max_ttl_seconds=,
                          idle_ttl_seconds=, on_timeout=, labels=, wait=True) -> Sandbox (running)
  client.sandboxes.list(labels={...}) / client.sandboxes.get(id)
  sandbox.files.upload_file(local_path, remote_path, mode=)   local path only, so content is staged in a temp dir
  sandbox.exec(command, cwd=, timeout_seconds=) -> SandboxProcessResult(status, stdout, stderr, exit_code, exit_reason)
  sandbox.stop() -> Sandbox (stopped)      sandbox.fork(name=, labels=) -> Sandbox (running)      sandbox.delete()

Flow (mirrors the official parallel-agents guide): create the baseline, upload snapshot.json and
rewind_sim.py into /work, STOP the baseline (freeze), fork it once per plan concurrently, run the
simulator in each fork, then always stop and delete the forks before the baseline (Archil refuses to
delete a sandbox that still has forks).

Honesty rules: every id returned comes from an SDK response; health is LIVE only after a real
successful API call in this process; no credentials (Archil, MongoDB, Gemini, Cognee) are ever passed
into a sandbox (``env`` is never set); the API key is never logged or returned.

The SDK is synchronous-with-``.aio``; this adapter uses the blocking interface from worker threads
(the SDK runs all I/O on its own background event loop), exactly as the official Python guide does.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.integrations.base import ProviderError, SandboxProvider

try:  # keep this module importable even if the SDK is missing or broken
    from archil import Archil
    from archil.errors import ArchilError

    _IMPORT_ERROR: str | None = None
except Exception as _e:  # noqa: BLE001
    Archil = None  # type: ignore[assignment,misc]

    class ArchilError(Exception):  # type: ignore[no-redef]
        """Placeholder so `except ArchilError` clauses stay valid without the SDK."""

        status: int | None = None
        code: str | None = None

    _IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

log = logging.getLogger("rewind.archil")

WORKDIR = "/work"
SIM_COMMAND = "python3 rewind_sim.py snapshot.json plan.json result.json"
PY_VERSION_COMMAND = "python3 -c 'import sys; print(sys.version.split()[0])'"
DEFAULT_BASE_IMAGE = "python:3.13"  # used by the official Archil examples; Debian-based with python3
SANDBOX_REGIONS = ("aws-us-east-1", "aws-us-west-2", "aws-eu-west-1")  # gcp-us-central1 has no sandboxes

LABEL_APP, APP = "app", "rewind"
LABEL_ROLE = "rewind-role"      # "baseline" | "fork"
LABEL_RUN = "rewind-run"
LABEL_PARENT = "rewind-parent"  # baseline sandbox id, on forks
LABEL_PLAN = "rewind-plan"
_RESERVED_LABELS = {LABEL_APP, LABEL_ROLE, LABEL_RUN, LABEL_PARENT, LABEL_PLAN}
_MAX_CALLER_LABELS = 16         # Archil allows 32 labels per sandbox
_LABEL_RE = re.compile(r"[^a-z0-9._-]+")
_BEARER_RE = re.compile(r"(?i)bearer\s+\S+")
_GONE_STATUSES = {"deleting", "deleted"}


def _spawn(fn: Callable[..., Any], *args: Any) -> cf.Future:
    """Run fn in a daemon thread and return a Future (daemon so a hung SDK call never blocks shutdown)."""
    fut: cf.Future = cf.Future()

    def runner() -> None:
        if not fut.set_running_or_notify_cancel():
            return
        try:
            fut.set_result(fn(*args))
        except BaseException as e:  # noqa: BLE001 - delivered to the waiter
            fut.set_exception(e)

    threading.Thread(target=runner, daemon=True, name="archil-worker").start()
    return fut


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _label(value: Any) -> str:
    v = _LABEL_RE.sub("-", str(value).lower()).strip("-._")[:63].strip("-._")
    return v or "x"


def _parse_json_stdout(stdout: str | None) -> dict | None:
    """The simulator prints the full result JSON (one line) on stdout."""
    s = (stdout or "").strip()
    if not s:
        return None
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else None
    except ValueError:
        pass
    for line in reversed(s.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                v = json.loads(line)
            except ValueError:
                continue
            if isinstance(v, dict):
                return v
    return None


def _status_of(e: BaseException) -> int | None:
    st = getattr(e, "status", None)
    return st if isinstance(st, int) else None


class _RunState:
    """Sandboxes created by one run_branches call, so cleanup can find them whatever failed."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.lock = threading.Lock()
        self.baseline: Any = None
        self.forks: dict[int, Any] = {}
        self.fork_inflight: set[int] = set()


class ArchilSandboxProvider(SandboxProvider):
    name = "archil"

    # Sandbox shape (Free plan: 1 vCPU-hour + 2 GiB-hours / month, 5 concurrent sandboxes).
    vcpu_count = 1
    mem_size_mib = 1024
    max_ttl_seconds = 900
    idle_ttl_seconds = 300
    on_timeout = "delete"          # safety net: an orphaned sandbox deletes itself when a TTL fires
    # Client-side bounds (instance-overridable; tests shrink them).
    request_timeout_s = 30.0
    create_timeout_s = 60.0     # measured live: 0.4-0.7 s
    step_timeout_s = 45.0       # measured live: <= 2.6 s
    fork_timeout_s = 60.0       # measured live: 0.75-2.75 s
    cleanup_timeout_s = 45.0    # measured live: <= 2.7 s
    deny_egress = True          # verified live: deny-all egress accepted on this plan and inherited by forks
    health_ttl_s = 60.0
    health_error_ttl_s = 15.0
    health_pending_ttl_s = 5.0
    health_probe_timeout_s = 3.0
    sweep_interval_s = 300.0
    sweep_max_age_s = 600.0

    def __init__(self, settings: Any):
        # Cheap: no network, no SDK client yet (lazy on first use).
        if _IMPORT_ERROR is not None or Archil is None:
            raise ProviderError(f"archil SDK not importable: {_IMPORT_ERROR}")
        self._api_key = (getattr(settings, "archil_api_key", "") or "").strip()
        self.region = (getattr(settings, "archil_region", "") or "").strip()
        self._base_url = (getattr(settings, "archil_base_url", "") or "").strip() or None
        if self.region and not self._base_url and self.region not in SANDBOX_REGIONS:
            raise ProviderError(
                f"ARCHIL_REGION={self.region!r} does not offer Archil sandboxes; "
                f"use one of {', '.join(SANDBOX_REGIONS)}")
        self.base_image = (os.environ.get("ARCHIL_BASE_IMAGE") or "").strip() or DEFAULT_BASE_IMAGE
        self.exec_timeout_s = max(5, int(float(getattr(settings, "sandbox_timeout_s", 60.0) or 60.0)))

        self._client: Any = None
        self._client_lock = threading.Lock()
        self._lock = threading.RLock()
        self._sandboxes: dict[str, Any] = {}       # live Sandbox objects by id (this process)
        self._parent: dict[str, str] = {}          # fork id -> baseline id
        self._last_stdout: dict[str, str] = {}     # env id -> full stdout of the last simulator exec
        self._health_cache: tuple[float, dict] | None = None   # (expires_at monotonic, value)
        self._probe_future: cf.Future | None = None
        self._last_ok: tuple[float, str] | None = None         # (wall time, operation)
        self._last_error: tuple[float, str] | None = None
        self._last_run: str | None = None
        self._sweep_future: cf.Future | None = None
        self._last_sweep_started = 0.0
        self.last_sweep_report: dict | None = None

    # ------------------------------------------------------------------ plumbing
    @property
    def configured(self) -> bool:
        return bool(self._api_key and self.region)

    @property
    def mode(self) -> str:  # type: ignore[override]
        """Honest mode: same answer as health_check() (cached; bounded probe when stale)."""
        return self.health_check()["mode"]

    def _target(self) -> str:
        return f"Archil sandboxes ({self.region or 'region unset'})"

    def _redact(self, text: Any) -> str:
        s = str(text)
        if self._api_key and len(self._api_key) >= 4:
            s = s.replace(self._api_key, "***")
        return _BEARER_RE.sub("Bearer ***", s)

    def _err(self, e: BaseException, limit: int = 300) -> str:
        if isinstance(e, ArchilError):
            head = f"{type(e).__name__}(status={getattr(e, 'status', None)}, code={getattr(e, 'code', None)})"
        else:
            head = type(e).__name__
        return self._redact(f"{head}: {e}")[:limit]

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                if not self.configured:
                    raise ProviderError("Archil UNCONFIGURED: set ARCHIL_API_KEY and ARCHIL_REGION")
                try:
                    # Credentials passed explicitly (verified: _archil.py _Archil.__init__ accepts api_key/region);
                    # os.environ is never touched.
                    self._client = Archil(api_key=self._api_key, region=self.region, base_url=self._base_url,
                                          timeout=self.request_timeout_s)
                except Exception as e:  # noqa: BLE001
                    raise ProviderError(f"Archil client init failed: {self._err(e)}") from None
            return self._client

    def _bounded(self, fn: Callable[[], Any], timeout_s: float, what: str) -> Any:
        fut = _spawn(fn)
        try:
            return fut.result(timeout=timeout_s)
        except cf.TimeoutError:
            raise ProviderError(f"Archil {what} did not finish within {timeout_s:.0f}s") from None

    def _note_ok(self, op: str) -> None:
        with self._lock:
            self._last_ok = (time.time(), op)

    def _note_error(self, op: str, e: BaseException) -> None:
        msg = f"{op}: {self._err(e, 200)}"
        with self._lock:
            self._last_error = (time.time(), msg)
            self._health_cache = (time.monotonic() + self.health_error_ttl_s, {
                "name": self.name, "mode": "ERROR", "target": self._target(),
                "detail": f"last Archil call failed — {msg}"})
        log.warning("archil %s failed: %s", op, msg)

    def _register(self, sb: Any, parent: str | None = None) -> None:
        with self._lock:
            self._sandboxes[sb.id] = sb
            if parent:
                self._parent[sb.id] = parent

    def _unregister(self, sid: str) -> None:
        with self._lock:
            self._sandboxes.pop(sid, None)
            self._parent.pop(sid, None)
            self._last_stdout.pop(sid, None)

    def _lookup(self, sid: str, missing_ok: bool = False) -> Any:
        with self._lock:
            sb = self._sandboxes.get(sid)
        if sb is not None:
            return sb
        try:
            sb = self._get_client().sandboxes.get(sid)
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            if _status_of(e) == 404:
                if missing_ok:
                    return None
            else:
                self._note_error("sandboxes.get", e)
            raise ProviderError(f"Archil sandbox {sid} could not be loaded: {self._err(e)}") from None
        self._register(sb)
        return sb

    def _orphan_from(self, e: BaseException) -> Any:
        """SandboxStartError carries `.latest` (the sandbox that failed to start). It still exists on Archil and
        must be deleted (a leaked fork would also block deleting its baseline). Returns a handle or None."""
        sid = getattr(getattr(e, "latest", None), "id", None)
        if not isinstance(sid, str) or not sid:
            return None
        try:
            return self._get_client().sandboxes.get(sid)
        except Exception as ge:  # noqa: BLE001
            log.warning("archil: could not load failed sandbox %s for cleanup: %s", sid, self._err(ge))
            return None

    def _labels(self, labels: dict | None, **ours: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in list((labels or {}).items())[:_MAX_CALLER_LABELS]:
            key = _label(k)
            if key in _RESERVED_LABELS or v is None:
                continue
            out[key] = _label(v)
        role, run_id = ours.get("role"), ours.get("run_id")
        if role:
            out[LABEL_ROLE] = role
        if run_id:
            out[LABEL_RUN] = _label(run_id)
        out[LABEL_APP] = APP  # always last: callers cannot drop the sweep label
        return out

    def _upload_text(self, sb: Any, text: str, remote_path: str, mode: int = 0o644) -> None:
        # Python SDK upload_file takes a local path only (_sandbox_files.py), so stage via a private temp dir.
        with tempfile.TemporaryDirectory(prefix="rewind-archil-") as d:
            p = Path(d) / Path(remote_path).name
            p.write_text(text, encoding="utf-8")
            sb.files.upload_file(str(p), remote_path, mode=mode)

    def _destroy(self, sb: Any) -> None:
        """stop -> delete (delete needs a stopped sandbox with no forks). 404 counts as already gone."""
        sid = sb.id
        try:
            stopped = sb.stop()
        except ArchilError as e:
            if _status_of(e) == 404:
                self._unregister(sid)
                return
            raise
        try:
            stopped.delete()
        except ArchilError as e:
            if _status_of(e) != 404:
                raise
        self._unregister(sid)

    def _destroy_many(self, sbs: list[Any], role: str, failed_ids: set[str] | None = None) -> list[str]:
        """Stop+delete sandboxes concurrently (bounded). Returns error strings; never raises."""
        errors: list[str] = []
        if not sbs:
            return errors
        futs = [(sb, _spawn(self._destroy, sb)) for sb in sbs]
        done, _ = cf.wait([f for _, f in futs], timeout=self.cleanup_timeout_s)
        for sb, f in futs:
            sid = getattr(sb, "id", "?")
            if f not in done:
                msg = f"{role} {sid}: stop/delete did not finish within {self.cleanup_timeout_s:.0f}s"
            elif f.exception() is not None:
                msg = f"{role} {sid}: {self._err(f.exception(), 240)}"
            else:
                continue
            errors.append(msg)
            if failed_ids is not None:
                failed_ids.add(sid)
            log.warning("archil cleanup: %s", msg)
        return errors

    def _network_kwargs(self) -> dict:
        """Sandboxes get no internet egress: the simulator is stdlib-only and needs nothing from outside."""
        if not self.deny_egress:
            return {}
        try:
            from archil import SandboxEgressPolicy, SandboxNetwork  # noqa: WPS433
        except Exception:  # noqa: BLE001 — older SDK / test fake: fall back to the default policy
            return {}
        return {"network": SandboxNetwork(egress=SandboxEgressPolicy(default="deny"))}

    def _create_and_seed(self, snapshot: dict, sim_source: str, labels: dict[str, str], run_id: str,
                         on_created: Callable[[Any], None]) -> tuple[Any, dict]:
        """Create the baseline sandbox, upload snapshot.json + rewind_sim.py, record the python runtime."""
        client = self._get_client()
        name = f"rewind-base-{run_id}"
        t0 = time.perf_counter()
        # NOTE: no `env` — nothing from this process (Mongo/Gemini/Cognee/Archil credentials) enters the VM.
        try:
            sb = self._bounded(lambda: client.sandboxes.create(
                name=name, base_image=self.base_image, vcpu_count=self.vcpu_count, mem_size_mib=self.mem_size_mib,
                max_ttl_seconds=self.max_ttl_seconds, idle_ttl_seconds=self.idle_ttl_seconds,
                on_timeout=self.on_timeout, labels=labels, wait=True, **self._network_kwargs()),
                self.create_timeout_s, "sandbox create")
        except Exception as e:
            orphan = self._orphan_from(e)  # created but failed to start: hand it to cleanup
            if orphan is not None:
                on_created(orphan)
            raise
        on_created(sb)
        self._note_ok("sandboxes.create")
        create_ms = _ms(t0)
        t1 = time.perf_counter()
        snap_text = json.dumps(snapshot, sort_keys=True)
        self._bounded(lambda: self._upload_text(sb, snap_text, f"{WORKDIR}/snapshot.json", 0o444),
                      self.step_timeout_s, "upload snapshot.json")
        self._bounded(lambda: self._upload_text(sb, sim_source, f"{WORKDIR}/rewind_sim.py", 0o755),
                      self.step_timeout_s, "upload rewind_sim.py")
        upload_ms = _ms(t1)
        t2 = time.perf_counter()
        res = self._bounded(lambda: sb.exec(PY_VERSION_COMMAND, cwd=WORKDIR, timeout_seconds=30),
                            self.step_timeout_s, "python3 version check")
        if res.status != "completed" or res.exit_code != 0:
            raise ProviderError(f"python3 is not runnable in image {self.base_image}: status={res.status} "
                                f"exit={res.exit_code} {self._redact((res.stderr or '')[-300:])}")
        py_version = (res.stdout or "").strip().splitlines()[-1] if (res.stdout or "").strip() else "unknown"
        info = {"sandbox_id": sb.id, "name": sb.name, "image": self.base_image, "python_version": py_version,
                "vcpu_count": self.vcpu_count, "mem_size_mib": self.mem_size_mib, "region": self.region,
                "create_ms": create_ms, "upload_ms": upload_ms, "runtime_check_ms": _ms(t2)}
        info["detail"] = (f"Archil sandbox {sb.name} ({sb.id}) image={self.base_image} python={py_version} "
                          f"{self.vcpu_count} vCPU/{self.mem_size_mib} MiB region={self.region}")
        return sb, info

    def _exec_sim(self, sb: Any, plan: dict) -> tuple[Any, float, float]:
        t0 = time.perf_counter()
        self._upload_text(sb, json.dumps(plan, sort_keys=True), f"{WORKDIR}/plan.json")
        upload_ms = _ms(t0)
        t1 = time.perf_counter()
        res = sb.exec(SIM_COMMAND, cwd=WORKDIR, timeout_seconds=self.exec_timeout_s)
        exec_ms = _ms(t1)
        with self._lock:
            self._last_stdout[sb.id] = res.stdout or ""
        return res, upload_ms, exec_ms

    def _read_result_file(self, sb: Any) -> dict | None:
        res = sb.exec(f"cat {WORKDIR}/result.json", cwd=WORKDIR, timeout_seconds=30)
        if res.status == "completed" and res.exit_code == 0:
            return _parse_json_stdout(res.stdout)
        return None

    # ------------------------------------------------------------------ primitive interface
    def create_baseline(self, snapshot: dict, sim_source: str, labels: dict) -> dict:
        t0 = time.perf_counter()
        run_id = uuid.uuid4().hex[:10]
        created: list[Any] = []

        def on_created(sb: Any) -> None:
            created.append(sb)
            self._register(sb)

        try:
            sb, info = self._create_and_seed(snapshot, sim_source, self._labels(labels, role="baseline", run_id=run_id),
                                             run_id, on_created)
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, ProviderError):
                self._note_error("create_baseline", e)
            for sb in created:  # never leave a half-built baseline behind
                try:
                    self._destroy(sb)
                except Exception as ce:  # noqa: BLE001
                    log.warning("archil cleanup of half-built baseline %s failed: %s", sb.id, self._err(ce))
            if isinstance(e, ProviderError):
                raise
            raise ProviderError(f"Archil create_baseline failed: {self._err(e)}") from None
        return {"baseline_id": sb.id, "detail": info["detail"], "duration_ms": _ms(t0)}

    def finalize_baseline(self, baseline_id: str) -> None:
        """Stop (freeze) the baseline so concurrent forks all boot from the same committed disk state."""
        sb = self._lookup(baseline_id)
        try:
            stopped = self._bounded(sb.stop, self.step_timeout_s, "stop baseline")
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            self._note_error("stop", e)
            raise ProviderError(f"Archil stop of baseline {baseline_id} failed: {self._err(e)}") from None
        self._note_ok("stop")
        self._register(stopped)

    def fork_environment(self, baseline_id: str, candidate_id: str) -> dict:
        t0 = time.perf_counter()
        base = self._lookup(baseline_id)
        labels = {k: v for k, v in (getattr(base, "labels", None) or {}).items()}
        labels.update({LABEL_ROLE: "fork", LABEL_PARENT: _label(baseline_id), LABEL_PLAN: _label(candidate_id),
                       LABEL_APP: APP})
        try:
            fork = self._bounded(lambda: base.fork(name=f"rewind-fork-{uuid.uuid4().hex[:12]}", labels=labels),
                                 self.fork_timeout_s, "fork")
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            self._note_error("fork", e)
            orphan = self._orphan_from(e)  # fork created but failed to boot: delete it now
            if orphan is not None:
                self._destroy_many([orphan], "failed fork")
            raise ProviderError(f"Archil fork of {baseline_id} failed: {self._err(e)}") from None
        self._note_ok("fork")
        self._register(fork, parent=baseline_id)
        return {"environment_id": fork.id, "baseline_id": baseline_id, "duration_ms": _ms(t0)}

    def execute_simulation(self, environment_id: str, plan: dict) -> dict:
        sb = self._lookup(environment_id)
        t0 = time.perf_counter()
        try:
            res, _, _ = self._bounded(lambda: self._exec_sim(sb, plan), self.exec_timeout_s + self.step_timeout_s,
                                      "simulator exec")
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            self._note_error("exec", e)
            raise ProviderError(f"Archil exec in {environment_id} failed: {self._err(e)}") from None
        self._note_ok("exec")
        return {"exit_code": res.exit_code, "status": res.status, "exit_reason": res.exit_reason,
                "stdout": (res.stdout or "")[-4000:], "stderr": self._redact((res.stderr or "")[-2000:]),
                "duration_ms": _ms(t0)}

    def collect_result(self, environment_id: str) -> dict:
        with self._lock:
            stdout = self._last_stdout.get(environment_id)
        parsed = _parse_json_stdout(stdout)
        if parsed is not None:
            return parsed
        sb = self._lookup(environment_id)
        try:
            parsed = self._bounded(lambda: self._read_result_file(sb), self.step_timeout_s, "read result.json")
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            self._note_error("exec", e)
            raise ProviderError(f"Archil read of result.json in {environment_id} failed: {self._err(e)}") from None
        if parsed is None:
            raise ProviderError(f"no parseable result.json in Archil sandbox {environment_id}")
        return parsed

    def cleanup_environment(self, environment_id: str) -> None:
        with self._lock:
            children = [cid for cid, pid in self._parent.items() if pid == environment_id]
        for cid in children:  # forks before their parent
            self.cleanup_environment(cid)
        sb = self._lookup(environment_id, missing_ok=True)
        if sb is None:  # already gone: idempotent
            self._unregister(environment_id)
            return
        errors = self._destroy_many([sb], "sandbox")
        if errors:
            raise ProviderError("; ".join(errors))

    # ------------------------------------------------------------------ real branching
    def run_branches(self, snapshot: dict, sim_source: str, plans: list[dict], labels: dict) -> dict:
        t0 = time.perf_counter()
        plans = list(plans or [])
        self._get_client()  # raises ProviderError when unconfigured / client init fails
        self._maybe_sweep_in_background()
        state = _RunState(uuid.uuid4().hex[:10])
        if not plans:  # nothing to branch: create nothing, claim nothing
            return {"baseline_id": None, "branches": [], "provider": self.name, "mode": self.mode, "total_ms": _ms(t0),
                    "baseline_detail": "no plans: no Archil sandboxes created", "cleanup_errors": [],
                    "run_id": state.run_id, "region": self.region}
        try:
            result = self._run_branches_inner(state, t0, snapshot, sim_source, plans, labels)
        except BaseException as e:
            cleanup_errors = self._cleanup_run(state)
            if not isinstance(e, Exception):
                raise
            self._note_error("run_branches", e)
            msg = str(e) if isinstance(e, ProviderError) else f"Archil run_branches failed: {self._err(e)}"
            if cleanup_errors:
                msg += f" (cleanup errors: {'; '.join(cleanup_errors)[:400]})"
            raise ProviderError(self._redact(msg)) from None
        tc = time.perf_counter()
        result["cleanup_errors"] = self._cleanup_run(state)
        result["cleanup_ms"] = _ms(tc)
        ok = sum(1 for b in result["branches"] if b.get("result") is not None)
        summary = (f"run {state.run_id}: {ok}/{len(plans)} branches simulated on Archil forks in "
                   f"{result['total_ms']:.0f} ms (baseline {result['baseline_id']})")
        with self._lock:
            self._last_run = summary
            self._health_cache = (time.monotonic() + self.health_ttl_s, {
                "name": self.name, "mode": "LIVE", "target": self._target(),
                "detail": f"real Archil calls succeeded — last {summary}"})
        log.info("archil %s; cleanup errors: %d", summary, len(result["cleanup_errors"]))
        return result

    def _run_branches_inner(self, state: _RunState, t0: float, snapshot: dict, sim_source: str,
                            plans: list[dict], labels: dict) -> dict:
        base_labels = self._labels(labels, role="baseline", run_id=state.run_id)

        def on_created(sb: Any) -> None:
            with state.lock:
                state.baseline = sb
            self._register(sb)

        # 1-2. baseline + files + runtime check
        baseline, info = self._create_and_seed(snapshot, sim_source, base_labels, state.run_id, on_created)
        log.info("archil run %s: baseline %s ready (%s)", state.run_id, baseline.id, info["python_version"])
        # 3. freeze: stop the baseline before forking (parallel-agents guide: base.stop(), then pool.map(base.fork))
        ts = time.perf_counter()
        stopped = self._bounded(baseline.stop, self.step_timeout_s, "stop baseline")
        self._note_ok("stop")
        with state.lock:
            state.baseline = stopped
        self._register(stopped)
        info["stop_ms"] = _ms(ts)
        info["status_after_stop"] = getattr(stopped, "status", None)

        # 3-4. fork once per plan concurrently; each worker then uploads plan.json and runs the simulator
        fork_labels = {k: v for k, v in base_labels.items() if k != LABEL_ROLE}
        futures = [_spawn(self._branch, i, plan, stopped, fork_labels, state, t0) for i, plan in enumerate(plans)]
        deadline = self.fork_timeout_s + self.step_timeout_s + self.exec_timeout_s + 30
        done, _ = cf.wait(futures, timeout=deadline)
        branches: list[dict] = []
        for i, (plan, fut) in enumerate(zip(plans, futures)):
            if fut in done and fut.exception() is None:
                branches.append(fut.result())
                continue
            with state.lock:
                fork = state.forks.get(i)
            err = (f"{type(fut.exception()).__name__}: {self._redact(fut.exception())}" if fut in done
                   else f"branch did not finish within {deadline:.0f}s (client-side deadline)")
            branches.append({"plan_id": plan.get("plan_id"), "environment_id": getattr(fork, "id", None),
                             "result": None, "error": err, "exit_code": None, "stderr": "", "duration_ms": None,
                             "fork_ms": None, "exec_ms": None})

        if not any(b.get("environment_id") for b in branches):
            first = next((b.get("error") for b in branches if b.get("error")), "unknown error")
            raise ProviderError(f"Archil: all {len(plans)} forks of baseline {stopped.id} failed: {first}")

        return {"baseline_id": stopped.id, "branches": branches, "provider": self.name, "mode": "LIVE",
                "total_ms": _ms(t0), "baseline_detail": info["detail"] + "; stopped before forking",
                "baseline": {k: v for k, v in info.items() if k != "detail"},
                "run_id": state.run_id, "region": self.region, "cleanup_errors": []}

    def _branch(self, idx: int, plan: dict, baseline: Any, fork_labels: dict[str, str], state: _RunState,
                t_run0: float) -> dict:
        rec: dict[str, Any] = {"plan_id": plan.get("plan_id"), "environment_id": None, "result": None, "error": None,
                               "exit_code": None, "stderr": "", "duration_ms": None, "fork_ms": None,
                               "exec_ms": None, "upload_ms": None, "status": None, "sandbox_name": None}
        t1 = time.perf_counter()
        rec["fork_started_ms"] = _ms(t_run0)  # offset from run start: shows the forks overlapping
        try:
            labels = dict(fork_labels)
            labels.update({LABEL_ROLE: "fork", LABEL_PARENT: _label(baseline.id),
                           LABEL_PLAN: _label(plan.get("plan_id") or idx)})
            with state.lock:
                state.fork_inflight.add(idx)
            try:
                fork = baseline.fork(name=f"rewind-{state.run_id}-b{idx}", labels=labels)
            except Exception as fe:
                orphan = self._orphan_from(fe)  # fork created but failed to boot: still must be deleted
                if orphan is not None:
                    with state.lock:
                        state.forks[idx] = orphan
                    self._register(orphan, parent=baseline.id)
                    rec["failed_fork_id"] = orphan.id
                raise
            finally:
                with state.lock:
                    state.fork_inflight.discard(idx)
            with state.lock:
                state.forks[idx] = fork
            self._register(fork, parent=baseline.id)
            self._note_ok("fork")
            rec["fork_ms"] = _ms(t1)
            rec["environment_id"] = fork.id
            rec["sandbox_name"] = getattr(fork, "name", None)

            res, rec["upload_ms"], rec["exec_ms"] = self._exec_sim(fork, plan)
            self._note_ok("exec")
            rec["status"] = res.status
            rec["exit_code"] = res.exit_code
            rec["stderr"] = self._redact((res.stderr or "")[-1000:])
            if res.status == "completed" and res.exit_code == 0:
                parsed = _parse_json_stdout(res.stdout)
                if parsed is None:  # stdout garbled/truncated: fall back to the file the simulator also wrote
                    parsed = self._read_result_file(fork)
                if parsed is None:
                    rec["error"] = "simulator exited 0 but produced no parseable result JSON"
                rec["result"] = parsed
            elif res.status == "completed" and res.exit_code == 1 and _parse_json_stdout(res.stdout) is not None:
                parsed = _parse_json_stdout(res.stdout)  # ok:false with 'fatal' reasons (e.g. snapshot invalid)
                rec["result"] = parsed
                rec["error"] = self._redact(f"simulator rejected input: {'; '.join(parsed.get('fatal') or [])[:300]}")
            elif res.status == "timed_out":
                rec["error"] = f"simulator timed out after {self.exec_timeout_s}s ({res.exit_reason or 'timed_out'})"
            else:
                tail = (res.stderr or res.exit_reason or "")[-400:]
                rec["error"] = self._redact(f"simulator exit {res.exit_code} ({res.status}): {tail}")
        except Exception as e:  # noqa: BLE001 - surfaced per branch, honestly
            self._note_error("branch", e)
            rec["error"] = self._err(e, 400)
        rec["duration_ms"] = _ms(t1)
        return rec

    def _cleanup_run(self, state: _RunState) -> list[str]:
        """Forks first (concurrently), then the baseline. Never raises."""
        errors: list[str] = []
        try:
            with state.lock:
                forks = list(state.forks.values())
                inflight = sorted(state.fork_inflight)
                baseline = state.baseline
            errors += self._destroy_many(forks, "fork")
            for i in inflight:
                errors.append(f"fork for branch {i} was still being created at cleanup; left for sweep_leaked()")
            if baseline is not None:
                errors += self._destroy_many([baseline], "baseline")
        except Exception as e:  # noqa: BLE001
            errors.append(f"cleanup crashed: {self._err(e)}")
            log.warning("archil cleanup crashed: %s", self._err(e))
        return errors

    # ------------------------------------------------------------------ leak sweeper
    def sweep_leaked(self, max_age_s: float = 1800) -> dict:
        """Stop and delete sandboxes labelled app=rewind older than max_age_s (forks before parents).
        Sandboxes this process is still using are skipped."""
        client = self._get_client()
        try:
            listed = client.sandboxes.list(labels={LABEL_APP: APP})
        except Exception as e:  # noqa: BLE001
            self._note_error("sandboxes.list", e)
            raise ProviderError(f"Archil sweep list failed: {self._err(e)}") from None
        self._note_ok("sandboxes.list")
        now = datetime.now(timezone.utc)
        with self._lock:
            live = set(self._sandboxes)
        report: dict[str, Any] = {"listed": len(listed), "deleted": [], "errors": [], "skipped_live": 0,
                                  "skipped_young": 0}
        old: list[Any] = []
        for sb in listed:
            if sb.id in live:
                report["skipped_live"] += 1
                continue
            if getattr(sb, "status", None) in _GONE_STATUSES:
                continue
            created = getattr(sb, "created_at", None)
            if isinstance(created, datetime):
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if (now - created).total_seconds() < max_age_s:
                    report["skipped_young"] += 1
                    continue
            old.append(sb)
        forks = [sb for sb in old if (getattr(sb, "labels", None) or {}).get(LABEL_ROLE) == "fork"]
        parents = [sb for sb in old if sb not in forks]
        for group, role in ((forks, "fork"), (parents, "sandbox")):  # forks before the sandboxes they came from
            failed: set[str] = set()
            report["errors"] += self._destroy_many(group, role, failed)
            report["deleted"] += [sb.id for sb in group if sb.id not in failed]
        if report["deleted"]:
            log.info("archil sweep deleted %d leaked sandbox(es)", len(report["deleted"]))
        return report

    def _maybe_sweep_in_background(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._sweep_future is not None and not self._sweep_future.done():
                return
            if self._last_sweep_started and now - self._last_sweep_started < self.sweep_interval_s:
                return
            self._last_sweep_started = now
            self._sweep_future = _spawn(self._sweep_quietly)

    def _sweep_quietly(self) -> dict | None:
        try:
            self.last_sweep_report = self.sweep_leaked(self.sweep_max_age_s)
        except Exception as e:  # noqa: BLE001 - best effort, never blocks a run
            self.last_sweep_report = {"error": self._err(e)}
            log.warning("archil leak sweep failed: %s", self._err(e))
        return self.last_sweep_report

    # ------------------------------------------------------------------ health
    def health_check(self) -> dict:
        base = {"name": self.name, "target": self._target()}
        if not self.configured:
            return {**base, "mode": "UNCONFIGURED", "detail": "set ARCHIL_API_KEY and ARCHIL_REGION"}
        with self._lock:
            cached = self._health_cache
            if cached is not None and time.monotonic() < cached[0]:
                return dict(cached[1])
            fut = self._probe_future
            if fut is None or fut.done():
                fut = self._probe_future = _spawn(self._probe)
        try:
            return dict(fut.result(timeout=self.health_probe_timeout_s))
        except cf.TimeoutError:
            value = {**base, "mode": "ERROR",
                     "detail": (f"Archil API probe (sandboxes.list) did not answer within "
                                f"{self.health_probe_timeout_s:.0f}s")}
            with self._lock:
                if self._probe_future is fut and not fut.done():
                    self._health_cache = (time.monotonic() + self.health_pending_ttl_s, value)
            return dict(value)

    def _probe(self) -> dict:
        base = {"name": self.name, "target": self._target()}
        t0 = time.perf_counter()
        try:
            listed = self._get_client().sandboxes.list(labels={LABEL_APP: APP})
        except Exception as e:  # noqa: BLE001
            self._note_error("sandboxes.list", e)  # also caches the ERROR value
            with self._lock:
                return dict(self._health_cache[1]) if self._health_cache else {**base, "mode": "ERROR",
                                                                                "detail": self._err(e)}
        self._note_ok("sandboxes.list")
        with self._lock:
            last_run = self._last_run
        value = {**base, "mode": "LIVE",
                 "detail": (f"sandboxes.list ok in {_ms(t0):.0f} ms ({len(listed)} sandbox(es) labelled app=rewind); "
                            f"image {self.base_image}; last run: {last_run or 'none yet'}")}
        with self._lock:
            self._health_cache = (time.monotonic() + self.health_ttl_s, value)
        return value
