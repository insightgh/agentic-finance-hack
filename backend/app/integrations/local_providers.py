"""Clearly-labelled LOCAL fallback providers.

These keep the product working without sponsor credentials.  They are never presented
as Cognee or Archil: their names are `local-memory` and `local-subprocess`, mode LOCAL,
and their identifiers are prefixed `local-`.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from app.config import REPO_ROOT
from app.integrations.base import MemoryProvider, ProviderError, SandboxProvider
from app.integrations.mongodb_adapter import get_db, iso

MEMORY_ID_RE = re.compile(r"\[rewind-memory-id:\s*([A-Za-z0-9_.:-]+)\]")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "of", "or", "and", "to", "for", "is", "are", "be", "in", "on", "with", "when", "if", "how",
         "should", "which", "what", "this", "that", "from", "by", "as", "it", "rewind", "memory", "id", "tenant", "type",
         "customer"}


def format_memory_text(tenant_id: str, memory: dict) -> str:
    """Canonical text stored in any memory provider.  The header lets us map recall hits back to the
    authoritative MongoDB memory registry (status, provenance, can_authorize)."""
    return (
        f"[rewind-memory-id: {memory['memory_id']}] [tenant: {tenant_id}] [customer: {memory.get('customer_id') or '*'}] "
        f"[type: {memory.get('memory_type', 'NOTE')}]\n{memory['content']}"
    )


def parse_memory_id(text: str) -> str | None:
    m = MEMORY_ID_RE.search(text or "")
    return m.group(1) if m else None


def _tokens(s: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((s or "").lower()) if t not in _STOP and len(t) > 1]


class LocalMemoryProvider(MemoryProvider):
    """Lexical memory store in MongoDB.  Honest stand-in for Cognee when it is not configured."""

    name = "local-memory"
    mode = "LOCAL"

    def __init__(self, reason: str = "Cognee not configured"):
        self.reason = reason

    @staticmethod
    def dataset(tenant_id: str) -> str:
        return f"rewind_{tenant_id}"

    def remember_verified(self, tenant_id: str, memory: dict) -> dict:
        text = format_memory_text(tenant_id, memory)
        get_db().local_memory_store.update_one(
            {"tenant_id": tenant_id, "memory_id": memory["memory_id"]},
            {"$set": {"tenant_id": tenant_id, "dataset": self.dataset(tenant_id), "memory_id": memory["memory_id"],
                      "customer_id": memory.get("customer_id"), "text": text, "tokens": _tokens(text),
                      "superseded_by": None, "updated_at": iso()}},
            upsert=True,
        )
        return {"reference": f"local:{self.dataset(tenant_id)}:{memory['memory_id']}", "dataset": self.dataset(tenant_id),
                "provider": self.name, "mode": self.mode, "detail": "stored in MongoDB local_memory_store"}

    def recall_context(self, tenant_id, customer_id, query, session_id=None, top_k=8):
        q = set(_tokens(query))
        items = []
        for doc in get_db().local_memory_store.find({"tenant_id": tenant_id, "dataset": self.dataset(tenant_id)}):
            toks = doc.get("tokens", [])
            if not toks:
                continue
            overlap = len(q.intersection(toks))
            if customer_id and doc.get("customer_id") == customer_id:
                overlap += 2
            if overlap <= 0:
                continue
            score = round(overlap / math.sqrt(len(set(toks)) + 1), 4)
            items.append({"memory_id": doc["memory_id"], "text": doc["text"], "score": score, "provider": self.name,
                          "reference": f"local:{doc['dataset']}:{doc['memory_id']}"})
        items.sort(key=lambda x: (-x["score"], x["memory_id"]))
        return items[:top_k]

    def supersede_memory(self, tenant_id, memory_id, replacement):
        get_db().local_memory_store.update_one(
            {"tenant_id": tenant_id, "memory_id": memory_id},
            {"$set": {"superseded_by": (replacement or {}).get("memory_id"), "updated_at": iso()}},
        )
        return {"status": "superseded", "detail": "local store annotated; MongoDB registry is authoritative"}

    def improve_memory(self, tenant_id, session_id=None):
        return {"called": False, "status": "not_supported",
                "detail": "LOCAL memory provider has no improvement workflow (Cognee improve() not called)"}

    def health_check(self):
        return {"name": self.name, "mode": self.mode, "target": "MongoDB local_memory_store (lexical recall)",
                "detail": f"LOCAL fallback — {self.reason}"}

    def reset_tenant(self, tenant_id):
        get_db().local_memory_store.delete_many({"tenant_id": tenant_id})


SANDBOX_ROOT = REPO_ROOT / ".local" / "sandboxes"
SCRUBBED_ENV = {"PATH": "/usr/bin:/bin:/usr/local/bin", "PYTHONHASHSEED": "0", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}


class LocalSubprocessSandboxProvider(SandboxProvider):
    """Each branch is a separate copy-on-write directory clone and a separate Python process
    with a scrubbed environment (no MongoDB, Gemini, Cognee or Archil credentials).
    This is NOT an Archil sandbox and is never labelled as one."""

    name = "local-subprocess"
    mode = "LOCAL"

    def __init__(self, reason: str = "Archil not configured", timeout_s: float = 30.0):
        self.reason = reason
        self.timeout_s = timeout_s
        SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)

    def _dir(self, env_id: str) -> Path:
        return SANDBOX_ROOT / env_id

    def create_baseline(self, snapshot, sim_source, labels):
        t0 = time.perf_counter()
        env_id = f"local-base-{uuid.uuid4().hex[:10]}"
        d = self._dir(env_id)
        d.mkdir(parents=True)
        (d / "snapshot.json").write_text(json.dumps(snapshot, sort_keys=True))
        (d / "rewind_sim.py").write_text(sim_source)
        (d / "labels.json").write_text(json.dumps(labels, sort_keys=True))
        os.chmod(d / "snapshot.json", 0o444)
        return {"baseline_id": env_id, "detail": f"directory {d.relative_to(REPO_ROOT)}",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def fork_environment(self, baseline_id, candidate_id):
        t0 = time.perf_counter()
        env_id = f"local-fork-{uuid.uuid4().hex[:10]}"
        src, dst = self._dir(baseline_id), self._dir(env_id)
        if sys.platform == "darwin":
            # APFS clonefile: copy-on-write fork of the baseline directory
            r = subprocess.run(["cp", "-c", "-R", str(src), str(dst)], capture_output=True)
            if r.returncode != 0:
                shutil.copytree(src, dst)
        else:
            shutil.copytree(src, dst)
        return {"environment_id": env_id, "baseline_id": baseline_id,
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def execute_simulation(self, environment_id, plan):
        d = self._dir(environment_id)
        (d / "plan.json").write_text(json.dumps(plan, sort_keys=True))
        t0 = time.perf_counter()
        try:
            r = subprocess.run(
                [sys.executable, "-I", "rewind_sim.py", "snapshot.json", "plan.json", "result.json"],
                cwd=d, env=SCRUBBED_ENV, capture_output=True, text=True, timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired:
            return {"exit_code": 124, "stdout": "", "stderr": "timeout", "duration_ms": round((time.perf_counter() - t0) * 1000, 1)}
        return {"exit_code": r.returncode, "stdout": r.stdout[-200:], "stderr": r.stderr[-2000:],
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def collect_result(self, environment_id):
        p = self._dir(environment_id) / "result.json"
        if not p.exists():
            raise ProviderError(f"no result.json in {environment_id}")
        return json.loads(p.read_text())

    def cleanup_environment(self, environment_id):
        d = self._dir(environment_id)
        if d.exists() and d.parent == SANDBOX_ROOT:
            for p in d.rglob("*"):
                try:
                    os.chmod(p, 0o644)
                except OSError:
                    pass
            shutil.rmtree(d, ignore_errors=True)

    def health_check(self):
        return {"name": self.name, "mode": self.mode, "target": "isolated subprocess per branch (APFS clone dirs)",
                "detail": f"LOCAL fallback, not Archil — {self.reason}"}
