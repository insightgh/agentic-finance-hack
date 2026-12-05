"""Application-owned provider interfaces.

These are Rewind's adapter contracts, not claims about any sponsor SDK's signatures.
Every provider reports an honest `mode`:
  LIVE          real provider call path is configured and healthy
  LOCAL         clearly-labelled local fallback implementation
  UNCONFIGURED  credentials missing (the registry then substitutes a LOCAL provider)
  ERROR         configured but failing
All interfaces are synchronous; adapters wrapping async SDKs run their own event loop.
"""
from __future__ import annotations

import abc
import concurrent.futures as cf
import time
from typing import Any

from app.models.reasoning import AllocationDecision, Investigation, LessonDraft, PlanSelectionExplanation, RecoveryPlanSet


class ProviderError(RuntimeError):
    pass


class MemoryProvider(abc.ABC):
    name: str = "memory"
    mode: str = "LOCAL"

    @abc.abstractmethod
    def remember_verified(self, tenant_id: str, memory: dict) -> dict:
        """Persist a memory record.  `memory` has memory_id, customer_id, memory_type, content, status, scope...

        Returns {"reference": str, "dataset": str, "provider": name, "mode": mode, "detail": str}.
        Must raise ProviderError on failure (never report success that did not happen)."""

    @abc.abstractmethod
    def recall_context(self, tenant_id: str, customer_id: str | None, query: str, session_id: str | None = None,
                       top_k: int = 8) -> list[dict]:
        """Return items: {"memory_id": str|None, "text": str, "score": float|None, "provider": name,
        "reference": str|None}.  memory_id is parsed from the `[rewind-memory-id: ...]` header we embed in
        every stored memory.  Must only search the tenant's own dataset."""

    @abc.abstractmethod
    def supersede_memory(self, tenant_id: str, memory_id: str, replacement: dict | None) -> dict:
        """Record in the provider that memory_id is superseded (by replacement, if given)."""

    @abc.abstractmethod
    def improve_memory(self, tenant_id: str, session_id: str | None = None) -> dict:
        """Trigger the provider's memory-improvement workflow.  Returns {"called": bool, "status": str, "detail": str}."""

    @abc.abstractmethod
    def health_check(self) -> dict:
        """{"name", "mode", "target", "detail"}"""

    def reset_tenant(self, tenant_id: str) -> None:  # pragma: no cover - optional
        return None


class SandboxProvider(abc.ABC):
    name: str = "sandbox"
    mode: str = "LOCAL"

    @abc.abstractmethod
    def create_baseline(self, snapshot: dict, sim_source: str, labels: dict) -> dict:
        """Create an isolated baseline environment holding snapshot.json + rewind_sim.py.
        Returns {"baseline_id": str, "detail": str, "duration_ms": float}."""

    @abc.abstractmethod
    def fork_environment(self, baseline_id: str, candidate_id: str) -> dict:
        """Branch the baseline.  Returns {"environment_id": str, "baseline_id": str, "duration_ms": float}."""

    @abc.abstractmethod
    def execute_simulation(self, environment_id: str, plan: dict) -> dict:
        """Write plan.json into the environment and run `python3 rewind_sim.py snapshot.json plan.json`.
        Returns {"exit_code": int, "stdout": str, "stderr": str, "duration_ms": float}."""

    @abc.abstractmethod
    def collect_result(self, environment_id: str) -> dict:
        """Return the parsed simulator result JSON from the environment."""

    @abc.abstractmethod
    def cleanup_environment(self, environment_id: str) -> None:
        ...

    @abc.abstractmethod
    def health_check(self) -> dict:
        ...

    def finalize_baseline(self, baseline_id: str) -> None:
        """Hook called after files are written and before forking (e.g. stop the VM so forks are consistent)."""
        return None

    def run_branches(self, snapshot: dict, sim_source: str, plans: list[dict], labels: dict) -> dict:
        """Create one baseline, fork one branch per plan, run all branches concurrently, clean up.

        Returns {"baseline_id", "branches": [{"plan_id", "environment_id", "result"|None, "error"|None,
        "exit_code", "duration_ms", "stderr"}], "provider": name, "mode": mode, "total_ms"}."""
        t0 = time.perf_counter()
        base = self.create_baseline(snapshot, sim_source, labels)
        baseline_id = base["baseline_id"]
        envs: list[str] = []
        try:
            self.finalize_baseline(baseline_id)
            with cf.ThreadPoolExecutor(max_workers=max(1, len(plans))) as ex:
                forks = list(ex.map(lambda p: self.fork_environment(baseline_id, p["plan_id"]), plans))
            envs = [f["environment_id"] for f in forks]

            def _run(pair):
                plan, env_id = pair
                t1 = time.perf_counter()
                try:
                    ex_res = self.execute_simulation(env_id, plan)
                    res = self.collect_result(env_id) if ex_res.get("exit_code") == 0 else None
                    return {"plan_id": plan["plan_id"], "environment_id": env_id, "result": res,
                            "error": None if res else f"simulator exit {ex_res.get('exit_code')}: {ex_res.get('stderr', '')[-400:]}",
                            "exit_code": ex_res.get("exit_code"), "stderr": ex_res.get("stderr", "")[-1000:],
                            "duration_ms": round((time.perf_counter() - t1) * 1000, 1)}
                except Exception as e:  # noqa: BLE001 - surfaced to orchestrator honestly
                    return {"plan_id": plan["plan_id"], "environment_id": env_id, "result": None,
                            "error": f"{type(e).__name__}: {e}", "exit_code": None, "stderr": "",
                            "duration_ms": round((time.perf_counter() - t1) * 1000, 1)}

            with cf.ThreadPoolExecutor(max_workers=max(1, len(plans))) as ex:
                branches = list(ex.map(_run, zip(plans, envs)))
            return {"baseline_id": baseline_id, "branches": branches, "provider": self.name, "mode": self.mode,
                    "total_ms": round((time.perf_counter() - t0) * 1000, 1), "baseline_detail": base.get("detail", "")}
        finally:
            for env in envs:
                try:
                    self.cleanup_environment(env)
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.cleanup_environment(baseline_id)
            except Exception:  # noqa: BLE001
                pass


class ReasoningProvider(abc.ABC):
    name: str = "reasoning"
    mode: str = "LOCAL"
    model: str = ""

    @abc.abstractmethod
    def investigate(self, ctx: dict[str, Any]) -> Investigation: ...

    @abc.abstractmethod
    def propose_plans(self, ctx: dict[str, Any]) -> RecoveryPlanSet: ...

    @abc.abstractmethod
    def decide_allocation(self, ctx: dict[str, Any]) -> AllocationDecision: ...

    @abc.abstractmethod
    def draft_lesson(self, ctx: dict[str, Any]) -> LessonDraft: ...

    @abc.abstractmethod
    def explain_selection(self, ctx: dict[str, Any]) -> PlanSelectionExplanation: ...

    @abc.abstractmethod
    def health_check(self) -> dict: ...
