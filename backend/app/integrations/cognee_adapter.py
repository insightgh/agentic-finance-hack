"""LIVE Cognee memory adapter (the counterpart of `LocalMemoryProvider`).

Two backends, picked from settings at construction (construction is cheap: no network, no cognee import):

* **cloud** - Cognee Cloud HTTP API called directly with httpx (`X-Api-Key` header, routes under
  `{COGNEE_BASE_URL}/api/v1/...`: remember (multipart), recall, improve, forget, datasets).
* **sdk**   - embedded `cognee` (verified against 1.6.12) with Gemini as BOTH the LLM and the embedding
  provider.  cognee is imported lazily on first use, after its environment is set, and every cognee
  coroutine runs on ONE dedicated background thread with its own asyncio loop (cognee keeps in-process
  locks and the embedded ladybug/lancedb stores hold file locks).  The public methods are synchronous
  and bridge with `asyncio.run_coroutine_threadsafe(...).result(timeout=...)`.

Tenant isolation (both backends): one dataset per tenant (`rewind_<tenant_id>`), `datasets=[that]` on
EVERY recall (omitting it would route across all readable datasets), and every recall hit whose
`[tenant: X]` header is not the caller's tenant is dropped.  In sdk mode each tenant also gets its own
cognee User (`<tenant>@rewind.local`, no password) passed as `user=` on every call.

Honesty: `health_check()` reports LIVE only after a real successful provider call (or a cheap real probe)
in this process; failures raise `ProviderError`; secrets are scrubbed from every returned string/log.
"""
from __future__ import annotations

import asyncio
import concurrent.futures as cf
import dataclasses
import hashlib
import importlib.util
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime
from importlib import metadata as importlib_metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import urlparse

from app.integrations.base import MemoryProvider, ProviderError
from app.integrations.local_providers import format_memory_text, parse_memory_id

try:  # httpx is only required for Cognee Cloud mode; keep this module importable without it.
    import httpx
except Exception as _httpx_exc:  # pragma: no cover - httpx ships with the backend
    httpx = None  # type: ignore[assignment]
    _HTTPX_IMPORT_ERROR = f"{type(_httpx_exc).__name__}: {_httpx_exc}"
else:
    _HTTPX_IMPORT_ERROR = ""

log = logging.getLogger("rewind.cognee")

PROVIDER_NAME = "cognee"
SUPERSEDED_PREFIX = "STATUS: SUPERSEDED"
TENANT_RE = re.compile(r"\[tenant:\s*([^\]]*?)\s*\]")
CUSTOMER_RE = re.compile(r"\[customer:\s*([^\]]*?)\s*\]")
_GOOGLE_KEY_RE = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")

# Timeouts (seconds).  A permanent remember runs add + cognify (LLM extraction): 10-60 s is normal.
REMEMBER_TIMEOUT_S = 120.0
IMPROVE_TIMEOUT_S = 180.0
SUPERSEDE_TIMEOUT_S = 120.0
RECALL_TIMEOUT_S = 30.0
FORGET_TIMEOUT_S = 60.0
INIT_TIMEOUT_S = 90.0        # import cognee (~2-4 s) + setup() (+ first-run relational migrations)
INIT_RETRY_S = 10.0          # don't hammer a failing init
HEALTH_BUDGET_S = 2.5        # health_check must stay under ~3 s
HEALTH_TTL_S = 30.0          # recent errors / probe results are trusted this long

EMBEDDING_DIMENSIONS = 768
_PROBE_EMAIL = "rewind-health-probe@rewind.local"


# ---------------------------------------------------------------------------------------------- helpers

def tenant_dataset(tenant_id: str) -> str:
    """Per-tenant dataset name (cognee rejects spaces and dots in dataset names)."""
    return "rewind_" + re.sub(r"[\s.]", "_", str(tenant_id))


def pinned_data_id(tenant_id: str, memory_id: str) -> uuid.UUID:
    """Deterministic cognee data_id for one Rewind memory (sdk mode pins it via DataItem.data_id)."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"rewind:{tenant_id}:{memory_id}")


def tenant_email(tenant_id: str) -> str:
    """`<tenant>@rewind.local`; ids that are not email-safe get a sanitised local part + short hash."""
    raw = str(tenant_id)
    local = re.sub(r"[^a-z0-9._+-]", "-", raw.lower()).strip(".-") or "tenant"
    if local != raw:
        local = f"{local}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return f"{local}@rewind.local"


def parse_tenant(text: str) -> str | None:
    m = TENANT_RE.search(text or "")
    return m.group(1) if m else None


def parse_customer(text: str) -> str | None:
    m = CUSTOMER_RE.search(text or "")
    return m.group(1) if m else None


def distance_to_similarity(value: Any) -> float | None:
    """cognee chunk hits carry the raw vector distance (cosine distance for the built-in adapters,
    lower is better).  Report cosine similarity = 1 - distance, clamped to [0, 1]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    d = float(value)
    if d != d:  # NaN
        return None
    return round(max(0.0, min(1.0, 1.0 - d)), 4)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a cognee pydantic object (SDK) or a plain dict (HTTP JSON)."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _exc_names(exc: BaseException) -> set[str]:
    return {cls.__name__ for cls in type(exc).__mro__}


def _short(exc: BaseException, limit: int = 240) -> str:
    return f"{type(exc).__name__}: {str(exc)[:limit]}"


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _external_metadata(tenant_id: str, memory: dict, **extra: Any) -> dict:
    effective = memory.get("effective_date") or memory.get("created_at")
    meta = {
        "memory_id": memory.get("memory_id"),
        "tenant_id": tenant_id,
        "customer_id": memory.get("customer_id"),
        "memory_type": memory.get("memory_type", "NOTE"),
        "status": memory.get("status"),
        "effective_date": effective,  # IMPROVE_EFFECTIVE_DATE_KEY default; used by review_conflicts
        **extra,
    }
    meta = {k: v for k, v in meta.items() if v is not None}
    return json.loads(json.dumps(meta, default=_json_default))


def _normalise_base_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ProviderError("COGNEE_BASE_URL must be an absolute http(s) URL, e.g. https://tenant-<id>.aws.cognee.ai")
    for suffix in ("/api/v1", "/api"):
        if u.endswith(suffix):
            u = u[: -len(suffix)]
            break
    return u


def _pkg_version(name: str) -> str:
    try:
        return importlib_metadata.version(name)
    except Exception:  # noqa: BLE001
        return "unknown"


class _CallerStateError(ProviderError):
    """Raised for caller/state problems (e.g. improving a tenant with no memory): not a provider failure,
    so it does not flip health_check() to ERROR."""


def _done_future(value: Any = True) -> cf.Future:
    fut: cf.Future = cf.Future()
    fut.set_result(value)
    return fut


def map_recall_hits(tenant_id: str, customer_id: str | None, dataset: str, hits: list[Any],
                    top_k: int) -> tuple[list[dict], dict]:
    """Map raw cognee recall hits (SDK objects or HTTP dicts) onto Rewind recall items.

    Drops system markers (reported in debug), non-graph sources, and anything whose `[tenant: X]` header
    (or dataset_name) is not this tenant's.  De-duplicates by memory_id keeping the best score.  If any
    duplicate carries a SUPERSEDED status line, the kept item's text is prefixed with one."""
    markers: list[dict] = []
    dropped_foreign = 0
    ignored_sources: dict[str, int] = {}
    best: dict[str, dict] = {}
    superseded_keys: set[str] = set()

    for hit in hits or []:
        source = _field(hit, "source")
        if source == "system":
            markers.append({k: _field(hit, k) for k in ("status", "text", "error_class", "error_message")})
            continue
        if source not in (None, "graph"):
            ignored_sources[str(source)] = ignored_sources.get(str(source), 0) + 1
            continue
        text = _field(hit, "text") or ""
        if not isinstance(text, str):
            text = str(text)
        hit_dataset = _field(hit, "dataset_name")
        if parse_tenant(text) != tenant_id or (hit_dataset and hit_dataset != dataset):
            dropped_foreign += 1
            continue
        memory_id = parse_memory_id(text)
        metadata = _field(hit, "metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        ref = metadata.get("data_id")
        key = memory_id or "chunk:" + str(metadata.get("chunk_id") or hashlib.sha1(text.encode("utf-8")).hexdigest())
        item = {"memory_id": memory_id, "text": text, "score": distance_to_similarity(_field(hit, "score")),
                "provider": PROVIDER_NAME, "reference": str(ref) if ref else None}
        if SUPERSEDED_PREFIX in text:
            superseded_keys.add(key)
        prev = best.get(key)
        if prev is None or (item["score"] or 0.0) > (prev["score"] or 0.0):
            best[key] = item

    for key in superseded_keys:
        kept = best[key]
        if SUPERSEDED_PREFIX not in kept["text"]:
            kept["text"] = (f"{SUPERSEDED_PREFIX} (a newer Cognee entry marks this memory superseded) "
                            f"— not valid for allocation decisions\n{kept['text']}")

    def _rank(it: dict) -> tuple:
        bonus = 0.1 if customer_id and parse_customer(it["text"]) == customer_id else 0.0  # ordering only
        return (-((it["score"] or 0.0) + bonus), it["memory_id"] or "")

    items = sorted(best.values(), key=_rank)[:top_k]
    debug = {"dataset": dataset, "raw_hits": len(hits or []), "returned": len(items), "markers": markers,
             "dropped_foreign_or_unlabelled": dropped_foreign, "ignored_sources": ignored_sources}
    return items, debug


# ------------------------------------------------------------------------------------- event-loop thread

class _LoopRunner:
    """One dedicated daemon thread running one asyncio loop.  Every cognee coroutine runs here."""

    def __init__(self, name: str = "rewind-cognee-loop"):
        self._name = name
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            loop = asyncio.new_event_loop()
            started = threading.Event()

            def _run() -> None:
                asyncio.set_event_loop(loop)
                loop.call_soon(started.set)
                loop.run_forever()

            thread = threading.Thread(target=_run, name=self._name, daemon=True)
            thread.start()
            if not started.wait(5):
                raise ProviderError("cognee event-loop thread failed to start")
            self._loop, self._thread = loop, thread
            return loop

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    def in_loop_thread(self) -> bool:
        return self._thread is not None and threading.current_thread() is self._thread

    def submit(self, factory: Callable[[], Any]) -> cf.Future:
        """Schedule `factory()` (a coroutine factory) on the loop.  The coroutine is only created once
        the loop exists, so a failed start never leaves an un-awaited coroutine behind."""
        loop = self._ensure()
        return asyncio.run_coroutine_threadsafe(factory(), loop)

    def stop(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
            if thread is not None:
                thread.join(timeout=5)
            if not loop.is_running():
                loop.close()


# ------------------------------------------------------------------------------------------- provider

class CogneeMemoryProvider(MemoryProvider):
    """Cognee-backed MemoryProvider (Cognee Cloud over HTTP, or the embedded cognee SDK with Gemini)."""

    name = PROVIDER_NAME
    mode = "LIVE"  # the call path; health_check() reports whether it is verified healthy

    def __init__(self, settings: Any):
        self.settings = settings
        pref = (getattr(settings, "cognee_mode", "auto") or "auto").strip().lower()
        if pref not in ("auto", "sdk", "cloud", "off"):
            raise ProviderError(f"unknown COGNEE_MODE={pref!r} (expected auto|sdk|cloud|off)")
        has_cloud = bool(getattr(settings, "cognee_api_key", "") and getattr(settings, "cognee_base_url", ""))
        has_sdk = bool(getattr(settings, "gemini_api_key", ""))
        if pref == "off":
            raise ProviderError("COGNEE_MODE=off")
        if pref in ("auto", "cloud") and has_cloud:
            backend = "cloud"
        elif pref in ("auto", "sdk") and has_sdk:
            backend = "sdk"
        elif pref == "cloud":
            raise ProviderError("COGNEE_MODE=cloud requires COGNEE_API_KEY and COGNEE_BASE_URL")
        elif pref == "sdk":
            raise ProviderError("COGNEE_MODE=sdk requires GEMINI_API_KEY (Gemini is cognee's LLM + embedding provider)")
        else:
            raise ProviderError("Cognee UNCONFIGURED: set COGNEE_API_KEY+COGNEE_BASE_URL (cloud) or GEMINI_API_KEY (sdk)")
        self.backend = backend
        self._secrets = [s for s in (getattr(settings, "cognee_api_key", ""), getattr(settings, "gemini_api_key", "")) if s]

        self._state_lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._last_ok: dict | None = None
        self._last_err: dict | None = None
        self._texts: dict[tuple[str, str], str] = {}  # (tenant, memory_id) -> stored text (supersede source)
        self._refs: dict[tuple[str, str], str] = {}   # (tenant, memory_id) -> cognee reference
        self.last_recall_debug: dict[str, dict] = {}  # tenant -> markers / drops of the last recall

        if backend == "cloud":
            if httpx is None:
                raise ProviderError(f"httpx unavailable (needed for Cognee Cloud mode): {_HTTPX_IMPORT_ERROR}")
            self._base = _normalise_base_url(settings.cognee_base_url)
            self.target = f"Cognee Cloud ({urlparse(self._base).netloc})"
            self._http: Any = None
            self._http_lock = threading.Lock()
            self._transport: Any = None  # test seam (httpx.MockTransport)
        else:
            if importlib.util.find_spec("cognee") is None:
                raise ProviderError("cognee package is not installed (expected cognee==1.6.12)")
            self._sdk_version = _pkg_version("cognee")
            self.target = f"Cognee SDK {self._sdk_version} (self-hosted, Gemini LLM+embeddings)"
            self._data_dir = Path(getattr(settings, "cognee_data_dir", "") or ".local/cognee").expanduser().absolute()
            self._runner = _LoopRunner()
            self._sdk: SimpleNamespace | None = None
            self._init_lock = threading.Lock()
            self._init_future: cf.Future | None = None
            self._init_failed_at: float | None = None
            self._init_notes: list[str] = []
            self._users: dict[str, Any] = {}
            self._probe_user: Any = None
            self._user_lock: asyncio.Lock | None = None  # created lazily on the loop thread

    # ------------------------------------------------------------------ MemoryProvider interface

    def remember_verified(self, tenant_id: str, memory: dict) -> dict:
        if not isinstance(memory, dict) or not memory.get("memory_id") or memory.get("content") is None:
            raise ProviderError("memory must include memory_id and content")
        memory_id = str(memory["memory_id"])
        ds = tenant_dataset(tenant_id)
        text = format_memory_text(tenant_id, memory)
        meta = _external_metadata(tenant_id, memory)
        tag = str(memory.get("customer_id") or "tenant")
        if self.backend == "cloud":
            body = self._run("remember", lambda: self._cloud_remember("remember", ds, text, meta=meta, node_set=[tag]))
            ref = self._cloud_reference(body, ds, memory_id, text)
            detail = (f"Cognee Cloud POST /api/v1/remember (permanent, self_improvement=false) status=completed "
                      f"dataset={ds} data_id={ref}")
        else:
            ref, detail = self._run("remember", lambda: self._sdk_call(
                lambda: self._a_remember(tenant_id, ds, memory_id, text, meta, tag), REMEMBER_TIMEOUT_S))
        with self._state_lock:
            self._texts[(tenant_id, memory_id)] = text
            self._refs[(tenant_id, memory_id)] = ref
        return {"reference": ref, "dataset": ds, "provider": self.name, "mode": "LIVE", "detail": detail}

    def recall_context(self, tenant_id: str, customer_id: str | None, query: str, session_id: str | None = None,
                       top_k: int = 8) -> list[dict]:
        top_k = max(1, int(top_k or 8))
        ds = tenant_dataset(tenant_id)
        q = (query or "").strip()
        if not q:
            return []
        fetch_k = min(max(top_k * 2, top_k + 4), 50)  # over-fetch: foreign/duplicate hits are dropped below
        if self.backend == "cloud":
            hits = self._run("recall", lambda: self._cloud_recall(ds, q, fetch_k))
        else:
            hits = self._run("recall", lambda: self._sdk_call(
                lambda: self._a_recall(tenant_id, ds, q, fetch_k), RECALL_TIMEOUT_S))
        items, debug = map_recall_hits(tenant_id, customer_id, ds, hits, top_k)
        # Verified (permanent) memory only: session scratch is never mixed into decision context.
        debug["search_type"] = "CHUNKS"
        debug["session_id_ignored"] = bool(session_id)
        with self._state_lock:
            self.last_recall_debug[tenant_id] = debug
        return items

    def supersede_memory(self, tenant_id: str, memory_id: str, replacement: dict | None) -> dict:
        ds = tenant_dataset(tenant_id)
        rep_id = (replacement or {}).get("memory_id")
        status_line = (f"{SUPERSEDED_PREFIX} by {rep_id} — not valid for allocation decisions" if rep_id
                       else f"{SUPERSEDED_PREFIX} — not valid for allocation decisions")
        if self.backend == "cloud":
            customer = (replacement or {}).get("customer_id")
            note = (f"[rewind-memory-id: {memory_id}] [tenant: {tenant_id}] [customer: {customer or '*'}] "
                    f"[type: SUPERSESSION]\n{status_line}. The Rewind MongoDB memory registry is authoritative.")
            meta = _external_metadata(tenant_id, {"memory_id": memory_id, "customer_id": customer,
                                                  "memory_type": "SUPERSESSION", "status": "SUPERSEDED"},
                                      superseded_by=rep_id)
            body = self._run("supersede", lambda: self._cloud_remember(
                "supersede", ds, note, meta=meta, node_set=[str(customer or "tenant")]))
            ref = self._cloud_reference(body, ds, memory_id, note)
            return {"status": "superseded",
                    "detail": (f"Cognee Cloud: supersession note stored for {memory_id} (data_id={ref}); original "
                               f"document kept, not deleted; MongoDB registry is authoritative")}
        new_text = f"{status_line}\n{self._original_text(tenant_id, str(memory_id))}"
        with self._state_lock:
            ref_hint = self._refs.get((tenant_id, str(memory_id)))
        out = self._run("supersede", lambda: self._sdk_call(
            lambda: self._a_supersede(tenant_id, ds, str(memory_id), new_text, ref_hint), SUPERSEDE_TIMEOUT_S))
        if out.get("status") == "superseded":
            with self._state_lock:
                self._texts[(tenant_id, str(memory_id))] = new_text
        return out

    def improve_memory(self, tenant_id: str, session_id: str | None = None) -> dict:
        ds = tenant_dataset(tenant_id)
        if self.backend == "cloud":
            return self._run("improve", lambda: self._cloud_improve(ds, session_id))
        return self._run("improve", lambda: self._sdk_call(
            lambda: self._a_improve(tenant_id, ds, session_id), IMPROVE_TIMEOUT_S))

    def reset_tenant(self, tenant_id: str) -> None:
        ds = tenant_dataset(tenant_id)
        if self.backend == "cloud":
            self._run("reset", lambda: self._cloud_forget(ds))
        else:
            self._run("reset", lambda: self._sdk_call(lambda: self._a_forget(tenant_id, ds), FORGET_TIMEOUT_S))
        with self._state_lock:
            for cache in (self._texts, self._refs):
                for key in [k for k in cache if k[0] == tenant_id]:
                    cache.pop(key, None)
            self.last_recall_debug.pop(tenant_id, None)

    def remember_session_note(self, tenant_id: str, session_id: str, text: str) -> dict:
        """Session (scratch) memory for the learning demo: no LLM call, self_improvement=False, so nothing
        is promoted until improve_memory(tenant_id, session_id) is called explicitly."""
        if not session_id or not (text or "").strip():
            raise ProviderError("session_id and non-empty text are required")
        ds = tenant_dataset(tenant_id)
        if self.backend == "cloud":
            self._run("session_note", lambda: self._cloud_remember("session_note", ds, text, session_id=session_id))
            detail = f"Cognee Cloud session memory stored (session_id={session_id}, self_improvement=false)"
        else:
            detail = self._run("session_note", lambda: self._sdk_call(
                lambda: self._a_session_note(tenant_id, ds, session_id, text), RECALL_TIMEOUT_S))
        return {"reference": f"session:{session_id}", "dataset": ds, "session_id": session_id,
                "provider": self.name, "mode": "LIVE", "detail": detail}

    def health_check(self) -> dict:
        """LIVE only on evidence: the most recent real call succeeded, or a cheap real probe just did.
        A recent failure is reported as ERROR for HEALTH_TTL_S, then re-probed.  Bounded by ~3 s."""
        base = {"name": self.name, "target": self.target}
        deadline = time.monotonic() + HEALTH_BUDGET_S
        known = self._health_from_events(base)
        if known is not None:
            return known
        if not self._probe_lock.acquire(timeout=HEALTH_BUDGET_S):
            return {**base, "mode": "ERROR", "detail": "not yet verified: a health probe is still in progress"}
        try:
            known = self._health_from_events(base)  # a concurrent probe may have just finished
            return known if known is not None else self._probe(base, deadline)
        finally:
            self._probe_lock.release()

    def _health_from_events(self, base: dict) -> dict | None:
        now = time.monotonic()
        with self._state_lock:
            ok, err = self._last_ok, self._last_err
        if ok is not None and (err is None or ok["t"] >= err["t"]):
            return {**base, "mode": "LIVE", "detail": self._live_detail(ok, err, now)}
        if err is not None and now - err["t"] < HEALTH_TTL_S:
            return {**base, "mode": "ERROR",
                    "detail": f"last {err['op']} failed {now - err['t']:.0f}s ago: {err['msg']}"[:400]}
        return None

    def close(self) -> None:
        """Release the HTTP client / stop the cognee loop thread (tests, shutdown)."""
        if self.backend == "cloud":
            with self._http_lock:
                if self._http is not None:
                    self._http.close()
                    self._http = None
        else:
            self._runner.stop()

    # ------------------------------------------------------------------ bookkeeping

    def _scrub(self, s: Any) -> str:
        out = str(s)
        for secret in self._secrets:
            if len(secret) >= 4:
                out = out.replace(secret, "***")
        return _GOOGLE_KEY_RE.sub("***", out)

    def _record_ok(self, op: str) -> None:
        with self._state_lock:
            self._last_ok = {"t": time.monotonic(), "op": op}

    def _record_err(self, op: str, msg: str) -> None:
        msg = self._scrub(msg)[:300]
        with self._state_lock:
            self._last_err = {"t": time.monotonic(), "op": op, "msg": msg}
        log.warning("cognee %s failed: %s", op, msg)

    def _chain_is_clean(self, exc: BaseException | None) -> bool:
        seen: set[int] = set()
        while exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            if self._scrub(str(exc)) != str(exc):
                return False
            exc = exc.__cause__ or exc.__context__
        return True

    def _wrap(self, msg: str, cause: BaseException, cls: type[ProviderError] = ProviderError) -> ProviderError:
        """ProviderError whose traceback chain never carries a secret (the cause is linked only if clean)."""
        err = cls(msg)
        err.__cause__ = cause if self._chain_is_clean(cause) else None
        err.__suppress_context__ = True
        return err

    def _run(self, op: str, fn: Callable[[], Any]) -> Any:
        """Run one real provider operation; record success/failure honestly for health_check()."""
        try:
            out = fn()
        except _CallerStateError as e:
            raise self._wrap(self._scrub(e), e, _CallerStateError)
        except ProviderError as e:
            msg = self._scrub(e)
            self._record_err(op, msg)
            raise self._wrap(msg if msg.startswith("Cognee ") else f"Cognee {op} failed: {msg}", e)
        except Exception as e:  # noqa: BLE001 - surfaced as ProviderError, never swallowed
            msg = self._scrub(_short(e))
            self._record_err(op, msg)
            raise self._wrap(f"Cognee {op} failed: {msg}", e)
        self._record_ok(op)
        return out

    def _live_detail(self, ok: dict, err: dict | None, now: float) -> str:
        age = f"{now - ok['t']:.0f}s ago"
        if ok["op"] == "probe":
            if self.backend == "cloud":
                detail = f"authenticated probe GET /api/v1/datasets OK ({age}); dataset per tenant: rewind_<tenant>"
            else:
                detail = (f"embedded cognee ready (setup + list_datasets probe OK, {age}); data dir {self._data_dir}; "
                          "Gemini LLM/embedding calls not yet exercised in this process")
        else:
            detail = f"last successful call: {ok['op']} {age}; dataset per tenant: rewind_<tenant>"
        if err is not None:
            detail += f"; earlier {err['op']} error: {err['msg'][:120]}"
        if self.backend == "sdk" and self._init_notes:
            detail += "; " + "; ".join(self._init_notes)
        return detail[:500]

    def _original_text(self, tenant_id: str, memory_id: str) -> str:
        with self._state_lock:
            text = self._texts.get((tenant_id, memory_id))
        if text is None:
            text = self._registry_text(tenant_id, memory_id)
        if text is None:
            text = format_memory_text(tenant_id, {
                "memory_id": memory_id, "customer_id": None, "memory_type": "NOTE",
                "content": "(original content not available to the adapter; see the MongoDB memory registry)"})
        lines = text.split("\n")
        while lines and lines[0].startswith(SUPERSEDED_PREFIX):  # never stack status lines
            lines.pop(0)
        return "\n".join(lines)

    def _registry_text(self, tenant_id: str, memory_id: str) -> str | None:
        """Best-effort read of the authoritative MongoDB memory registry (used only to rebuild the original
        text for cognee.update when this process did not store the memory itself)."""
        try:
            from app.integrations.mongodb_adapter import get_db  # noqa: WPS433

            doc = get_db().memory_records.find_one(
                {"tenant_id": tenant_id, "memory_id": memory_id},
                {"_id": 0, "memory_id": 1, "content": 1, "customer_id": 1, "memory_type": 1}, max_time_ms=2000)
            if doc and doc.get("content") is not None:
                return format_memory_text(tenant_id, doc)
        except Exception as e:  # noqa: BLE001
            log.debug("memory registry lookup failed: %s", type(e).__name__)
        return None

    # ------------------------------------------------------------------ Cognee Cloud (HTTP)

    def _client(self) -> Any:
        with self._http_lock:
            if self._http is None:
                kwargs: dict[str, Any] = {
                    "base_url": self._base,
                    "headers": {"X-Api-Key": self.settings.cognee_api_key, "Accept": "application/json",
                                "User-Agent": "rewind-cognee-adapter"},
                    "timeout": RECALL_TIMEOUT_S,
                    "follow_redirects": True,
                }
                if self._transport is not None:
                    kwargs["transport"] = self._transport
                self._http = httpx.Client(**kwargs)
            return self._http

    def _cloud_request(self, op: str, method: str, path: str, *, timeout: float, **kwargs: Any) -> Any:
        try:
            return self._client().request(method, path, timeout=timeout, **kwargs)
        except httpx.TimeoutException as e:
            raise ProviderError(f"Cognee {op} failed: timed out after {timeout:.0f}s ({type(e).__name__})") from e
        except httpx.HTTPError as e:
            raise ProviderError(f"Cognee {op} failed: {self._scrub(_short(e))}") from e

    def _http_error(self, op: str, resp: Any) -> ProviderError:
        hint = {401: " (API key rejected)", 402: " (token budget exhausted)", 403: " (no permission)",
                404: " (not found)", 409: " (processing error)", 413: " (quota exceeded)",
                429: " (rate limited)"}.get(resp.status_code, "")
        body = self._scrub(resp.text[:200]).replace("\n", " ")
        return ProviderError(f"Cognee {op} failed: HTTP {resp.status_code}{hint}: {body}")

    def _expect_json(self, op: str, resp: Any) -> Any:
        if resp.status_code >= 400:
            raise self._http_error(op, resp)
        try:
            return resp.json()
        except ValueError as e:
            raise ProviderError(f"Cognee {op} failed: non-JSON response (HTTP {resp.status_code})") from e

    def _cloud_remember(self, op: str, ds: str, text: str, *, meta: dict | None = None,
                        node_set: list[str] | None = None, session_id: str | None = None) -> dict:
        # Every field is sent as a multipart part ((None, value) = plain form field).
        parts: list[tuple[str, Any]] = [
            ("datasetName", (None, ds)),
            ("self_improvement", (None, "false")),
            ("run_in_background", (None, "false")),
        ]
        for tag in node_set or []:
            parts.append(("node_set", (None, tag)))
        if session_id:
            # Session writes store text; uploads would be coerced to "[file: ...]" placeholders and skipped.
            parts.append(("session_id", (None, session_id)))
            parts.append(("raw_data", (None, text)))
        else:
            if meta:
                parts.append(("external_metadata", (None, json.dumps([meta]))))
            # Upload as a text file (stored verbatim, never read as a URL/path).  Content-hash filename, as
            # cognee's own CloudClient does: a fixed name makes concurrent uploads collide (409).
            fname = f"text_{hashlib.md5(text.encode('utf-8')).hexdigest()}.txt"
            parts.append(("data", (fname, text.encode("utf-8"), "text/plain")))
        resp = self._cloud_request(op, "POST", "/api/v1/remember", files=parts, timeout=REMEMBER_TIMEOUT_S)
        body = self._expect_json(op, resp)
        expected = "session_stored" if session_id else "completed"
        status = body.get("status") if isinstance(body, dict) else None
        if status != expected:
            err = body.get("error") if isinstance(body, dict) else None
            raise ProviderError(f"Cognee {op} failed: remember returned status={status!r} (expected {expected!r})"
                                f"{': ' + self._scrub(str(err))[:200] if err else ''}")
        return body

    def _cloud_reference(self, body: dict, ds: str, memory_id: str, text: str = "") -> str:
        """Resolve the data_id of the item just stored.  Verified live: remember's `items` lists every item
        in the dataset in unstable order, so items[0] is unreliable; match on md5(text) == contentHash."""
        md5 = hashlib.md5(text.encode("utf-8")).hexdigest() if text else None
        items = [i for i in (body.get("items") or []) if isinstance(i, dict)]
        if md5:
            hit = [i for i in items if (i.get("content_hash") or i.get("contentHash")) == md5 and i.get("id")]
            if hit:
                return str(hit[0]["id"])
            if len(items) == 1 and items[0].get("id"):
                return str(items[0]["id"])  # only one item processed: unambiguous
            dsid = body.get("dataset_id")
            if dsid:
                try:
                    r = self._client().get(f"/api/v1/datasets/{dsid}/data", timeout=15)
                    if r.status_code == 200 and isinstance(r.json(), list):
                        rows = [d for d in r.json() if isinstance(d, dict) and d.get("contentHash") == md5 and d.get("id")]
                        if rows:
                            rows.sort(key=lambda d: str(d.get("createdAt") or ""), reverse=True)
                            return str(rows[0]["id"])
                except Exception:  # noqa: BLE001 — reference lookup is best-effort
                    pass
        if len(items) == 1 and items[0].get("id"):
            return str(items[0]["id"])
        return f"cognee-cloud:{body.get('dataset_id') or ds}:{memory_id}"

    def _cloud_recall(self, ds: str, query: str, k: int) -> list:
        payload = {"query": query, "search_type": "CHUNKS", "datasets": [ds], "top_k": k,
                   "only_context": False, "include_references": False, "stream": False}
        resp = self._cloud_request("recall", "POST", "/api/v1/recall", json=payload, timeout=RECALL_TIMEOUT_S)
        if resp.status_code == 404:
            low = resp.text.lower()
            if "dataset" in low and "not found" in low:
                return []  # tenant has no memory yet: a real, successful (empty) answer
        body = self._expect_json("recall", resp)
        if not isinstance(body, list):
            raise ProviderError("Cognee recall failed: unexpected response shape (expected a JSON list)")
        return body

    def _cloud_improve(self, ds: str, session_id: str | None) -> dict:
        payload: dict[str, Any] = {"dataset_name": ds, "run_in_background": False}
        if session_id:
            payload["session_ids"] = [session_id]
        resp = self._cloud_request("improve", "POST", "/api/v1/improve", json=payload, timeout=IMPROVE_TIMEOUT_S)
        body = self._expect_json("improve", resp)
        if not isinstance(body, dict):
            raise ProviderError("Cognee improve failed: unexpected response shape")
        status = body.get("status") or f"http_{resp.status_code}"
        summary = ",".join(f"{s.get('stage')}={s.get('status')}" for s in body.get("stages") or [] if isinstance(s, dict))
        if status == "errored":
            raise ProviderError(f"Cognee improve failed: status=errored stages: {summary or 'n/a'}"
                                f"{'; ' + self._scrub(str(body.get('error')))[:160] if body.get('error') else ''}")
        return {"called": True, "status": status,
                "detail": f"POST /api/v1/improve dataset={ds} session_ids={[session_id] if session_id else []} "
                          f"stages: {summary or 'n/a'}"}

    def _cloud_forget(self, ds: str) -> dict:
        resp = self._cloud_request("reset", "POST", "/api/v1/forget", json={"dataset": ds}, timeout=FORGET_TIMEOUT_S)
        if resp.status_code == 404:
            return {"status": "not_found"}
        body = self._expect_json("reset", resp)
        return body if isinstance(body, dict) else {"status": "success"}

    # ------------------------------------------------------------------ embedded SDK (sdk mode)

    def _sdk_env(self) -> dict[str, str]:
        """Environment cognee reads (pydantic-settings, cached on first read) - set BEFORE importing it."""
        s = self.settings
        model = (getattr(s, "gemini_model", "") or "gemini-2.5-flash").strip()
        llm_model = model if model.startswith("gemini/") else f"gemini/{model}"
        emb = (getattr(s, "gemini_embedding_model", "") or "gemini/gemini-embedding-001").strip()
        emb_model = emb if "/" in emb else f"gemini/{emb}"
        root = self._data_dir
        return {
            "LLM_PROVIDER": "gemini",
            "LLM_MODEL": llm_model,
            "LLM_API_KEY": s.gemini_api_key,
            "EMBEDDING_PROVIDER": "gemini",
            "EMBEDDING_MODEL": emb_model,
            "EMBEDDING_DIMENSIONS": str(EMBEDDING_DIMENSIONS),
            "EMBEDDING_API_KEY": s.gemini_api_key,
            "SYSTEM_ROOT_DIRECTORY": str(root / "system"),
            "DATA_ROOT_DIRECTORY": str(root / "data"),
            "COGNEE_LOGS_DIR": str(root / "logs"),
            "TELEMETRY_DISABLED": "1",
            "GLINER_AUTO_INSTALL": "false",
            "AUTO_FEEDBACK": "false",
            "IMPROVE_AUTO_ENABLED": "false",
            # `import cognee` loads ONE .env with override=True (cognee/shared/env_file.py): COGNEE_ENV_FILE if
            # set, else the first .env found upward from the cwd or from the cognee package dir (i.e. this
            # repo's .env).  Point it at an empty adapter-owned file so the project .env can neither override
            # the values above nor copy every secret it holds into os.environ.
            "COGNEE_ENV_FILE": str(root / "cognee.env"),
        }

    def _sdk_start_init(self) -> cf.Future:
        with self._init_lock:
            if self._sdk is not None:
                return _done_future()
            fut = self._init_future
            if fut is not None:
                failed = fut.done() and (fut.cancelled() or fut.exception() is not None)
                if not failed:
                    return fut
                if time.monotonic() - (self._init_failed_at or 0.0) < INIT_RETRY_S:
                    return fut
            fut = self._runner.submit(self._a_init)

            def _mark(f: cf.Future) -> None:
                if f.cancelled() or f.exception() is not None:
                    self._init_failed_at = time.monotonic()

            fut.add_done_callback(_mark)
            self._init_future = fut
            return fut

    def _sdk_ensure(self, timeout: float = INIT_TIMEOUT_S) -> None:
        fut = self._sdk_start_init()
        try:
            fut.result(timeout=timeout)
        except (Exception, cf.CancelledError) as e:  # noqa: BLE001
            if isinstance(e, TimeoutError) and not fut.done():
                raise ProviderError(f"cognee SDK initialisation still running after {timeout:.0f}s") from e
            raise ProviderError(f"cognee SDK initialisation failed: {self._scrub(_short(e))}") from e
        if self._sdk is None:
            raise ProviderError("cognee SDK initialisation did not complete")

    def _sdk_call(self, factory: Callable[[], Any], timeout: float) -> Any:
        if self._runner.in_loop_thread():
            raise ProviderError("re-entrant call from the cognee loop thread")
        self._sdk_ensure()
        fut = self._runner.submit(factory)
        try:
            return fut.result(timeout=timeout)
        except TimeoutError:
            if fut.done():  # the coroutine itself raised TimeoutError
                raise
            fut.cancel()
            raise ProviderError(f"timed out after {timeout:.0f}s") from None

    async def _a_init(self) -> bool:
        """Runs on the loop thread: set env, import cognee, setup()."""
        env = self._sdk_env()
        preloaded = "cognee" in sys.modules
        for sub in ("system", "data", "logs"):
            (self._data_dir / sub).mkdir(parents=True, exist_ok=True)
        env_file = Path(env["COGNEE_ENV_FILE"])
        if not env_file.is_file():
            env_file.write_text("# Intentionally empty: Rewind configures cognee through the process environment.\n")
        prior_env_file = os.environ.get("COGNEE_ENV_FILE")
        if prior_env_file and prior_env_file != env["COGNEE_ENV_FILE"]:
            self._init_notes.append("COGNEE_ENV_FILE was replaced by the adapter's own (empty) env file")
        os.environ.update(env)
        import cognee  # noqa: WPS433 - lazy by design
        from cognee.modules.engine.operations.setup import setup  # noqa: WPS433
        from cognee.modules.users.methods import create_user, get_user_by_email  # noqa: WPS433

        data_item_cls: Any = None
        data_item_fields: set[str] = set()
        try:
            from cognee.tasks.ingestion.data_item import DataItem  # noqa: WPS433

            data_item_cls = DataItem
            data_item_fields = {f.name for f in dataclasses.fields(DataItem)}
        except Exception as e:  # noqa: BLE001
            self._init_notes.append(f"DataItem unavailable ({type(e).__name__}): plain-text ingestion, no pinned data ids")
        self._reconcile_config(cognee, env, preloaded)
        await setup()
        self._sdk = SimpleNamespace(cognee=cognee, SearchType=cognee.SearchType, create_user=create_user,
                                    get_user_by_email=get_user_by_email, DataItem=data_item_cls,
                                    data_item_fields=data_item_fields)
        log.info("cognee SDK %s initialised (Gemini LLM+embeddings, data dir %s)", self._sdk_version, self._data_dir)
        return True

    def _reconcile_config(self, cognee: Any, env: dict[str, str], preloaded: bool) -> None:
        """If cognee was imported (and its config cached) before us, re-apply our config programmatically."""
        try:
            from cognee.shared.env_file import load_env_file  # noqa: WPS433 - returns the cached resolution

            loaded = load_env_file()
            if loaded and os.path.abspath(loaded) != os.path.abspath(env["COGNEE_ENV_FILE"]):
                self._init_notes.append(f"cognee had already loaded {loaded} into the environment")
        except Exception:  # noqa: BLE001
            pass
        try:
            from cognee.base_config import get_base_config  # noqa: WPS433
            from cognee.infrastructure.databases.vector.embeddings.config import get_embedding_config  # noqa: WPS433
            from cognee.infrastructure.llm.config import get_llm_config  # noqa: WPS433

            llm, emb, base = get_llm_config(), get_embedding_config(), get_base_config()
            stale = []
            if (llm.llm_provider, llm.llm_model, llm.llm_api_key) != ("gemini", env["LLM_MODEL"], env["LLM_API_KEY"]):
                stale.append("llm")
            if (emb.embedding_provider, emb.embedding_model, int(emb.embedding_dimensions or 0)) != (
                    "gemini", env["EMBEDDING_MODEL"], EMBEDDING_DIMENSIONS):
                stale.append("embedding")
            if (os.path.abspath(str(base.system_root_directory)) != env["SYSTEM_ROOT_DIRECTORY"]
                    or os.path.abspath(str(base.data_root_directory)) != env["DATA_ROOT_DIRECTORY"]):
                stale.append("storage")
            if not stale:
                return
            cognee.config.set_llm_config({"llm_provider": "gemini", "llm_model": env["LLM_MODEL"],
                                          "llm_api_key": env["LLM_API_KEY"]})
            cognee.config.set_embedding_config({"embedding_provider": "gemini", "embedding_model": env["EMBEDDING_MODEL"],
                                                "embedding_dimensions": EMBEDDING_DIMENSIONS,
                                                "embedding_api_key": env["EMBEDDING_API_KEY"]})
            cognee.config.system_root_directory(env["SYSTEM_ROOT_DIRECTORY"])
            cognee.config.data_root_directory(env["DATA_ROOT_DIRECTORY"])
            why = "cognee was imported before the adapter" if preloaded else "config differed after import"
            self._init_notes.append(f"{why}; re-applied {','.join(stale)} config programmatically")
        except Exception as e:  # noqa: BLE001
            self._init_notes.append(f"config verification skipped ({type(e).__name__})")

    async def _a_tenant_user(self, tenant_id: str, create: bool = True) -> Any:
        user = self._users.get(tenant_id)
        if user is not None:
            return user
        if self._user_lock is None:
            self._user_lock = asyncio.Lock()
        async with self._user_lock:
            user = self._users.get(tenant_id)
            if user is not None:
                return user
            sdk = self._sdk
            email = tenant_email(tenant_id)
            user = await sdk.get_user_by_email(email)
            if user is None and create:
                try:
                    user = await sdk.create_user(email=email, password=None)
                except Exception as e:  # noqa: BLE001
                    if "UserAlreadyExists" not in _exc_names(e):
                        raise
                    user = await sdk.get_user_by_email(email)
                if user is None:
                    raise ProviderError(f"could not create the cognee user for tenant {tenant_id}")
            if user is not None:
                self._users[tenant_id] = user
            return user

    async def _a_dataset_id(self, user: Any, ds: str) -> Any:
        for d in await self._sdk.cognee.datasets.list_datasets(user=user) or []:
            owner = _field(d, "owner_id")
            if _field(d, "name") == ds and (owner is None or str(owner) == str(_field(user, "id"))):
                return _field(d, "id")
        return None

    async def _a_remember(self, tenant_id: str, ds: str, memory_id: str, text: str, meta: dict,
                          tag: str) -> tuple[str, str]:
        sdk = self._sdk
        user = await self._a_tenant_user(tenant_id)
        pinned = pinned_data_id(tenant_id, memory_id)
        kwargs: dict[str, Any] = {"dataset_name": ds, "self_improvement": False, "raise_on_error": False, "user": user}
        if sdk.DataItem is not None:
            item_kwargs: dict[str, Any] = {"data": text, "data_id": pinned, "external_metadata": meta, "node_set": [tag]}
            if "literal_text" in sdk.data_item_fields:
                item_kwargs["literal_text"] = True
            payload: Any = sdk.DataItem(**item_kwargs)
        else:
            payload = text
            kwargs["node_set"] = [tag]
        res = await sdk.cognee.remember(payload, **kwargs)  # permanent: no session_id
        status = _field(res, "status")
        if status != "completed":
            err = _field(res, "error") or ""
            raise ProviderError(f"Cognee remember failed: status={status!r} {self._scrub(err)[:200]}".rstrip())
        items = _field(res, "items") or []
        if items and isinstance(items[0], dict) and items[0].get("id"):
            ref = str(items[0]["id"])
        elif sdk.DataItem is not None:
            ref = str(pinned)
        else:
            ref = f"{_field(res, 'dataset_id') or ds}:{_field(res, 'content_hash') or memory_id}"
        elapsed = _field(res, "elapsed_seconds")
        detail = (f"cognee.remember permanent (add+cognify, self_improvement=False) status=completed dataset={ds} "
                  f"data_id={ref}" + (f" in {elapsed:.1f}s" if isinstance(elapsed, (int, float)) else ""))
        after = _field(res, "after_run_error")
        if after:
            detail += f"; after-run step reported: {self._scrub(after)[:120]}"
        return ref, detail

    async def _a_recall(self, tenant_id: str, ds: str, query: str, k: int) -> list:
        sdk = self._sdk
        user = await self._a_tenant_user(tenant_id, create=False)
        if user is None:
            return []  # tenant never stored anything: no user, no dataset
        try:
            res = await sdk.cognee.recall(query, sdk.SearchType.CHUNKS, datasets=[ds], top_k=k, user=user)
        except Exception as e:  # noqa: BLE001
            if _exc_names(e) & {"DatasetNotFoundError", "NoDataError"}:
                return []
            raise
        return list(res or [])

    async def _a_supersede(self, tenant_id: str, ds: str, memory_id: str, new_text: str,
                           ref_hint: str | None) -> dict:
        sdk = self._sdk
        not_found = {"status": "not_found",
                     "detail": f"memory {memory_id} is not stored in Cognee dataset {ds}; MongoDB registry is authoritative"}
        user = await self._a_tenant_user(tenant_id, create=False)
        if user is None:
            return not_found
        ds_id = await self._a_dataset_id(user, ds)
        if ds_id is None:
            return not_found
        try:
            data_id = uuid.UUID(str(ref_hint)) if ref_hint else pinned_data_id(tenant_id, memory_id)
        except ValueError:
            data_id = pinned_data_id(tenant_id, memory_id)
        try:
            res = await sdk.cognee.update(data_id=data_id, data=new_text, dataset_id=ds_id, user=user)
        except Exception as e:  # noqa: BLE001
            if "UpdateTargetNotFoundError" in _exc_names(e):
                return not_found
            raise
        status = _field(res, "status")
        if status == "failed":
            err = _field(res, "error") or {}
            raise ProviderError(f"Cognee supersede failed: cognee.update status=failed {self._scrub(err)[:200]}")
        return {"status": "superseded",
                "detail": (f"cognee.update(data_id={data_id}) status={status}: document kept (not deleted) and its text "
                           f"now leads with a SUPERSEDED status line; MongoDB registry is authoritative")}

    async def _a_improve(self, tenant_id: str, ds: str, session_id: str | None) -> dict:
        sdk = self._sdk
        user = await self._a_tenant_user(tenant_id, create=False)
        if user is None:
            raise _CallerStateError(f"Cognee improve failed: tenant {tenant_id} has no Cognee memory yet")
        kwargs: dict[str, Any] = {"user": user}
        if session_id:
            kwargs["session_ids"] = [session_id]
        res = await sdk.cognee.improve(dataset=ds, **kwargs)
        status = _field(res, "status")
        if hasattr(res, "stage_summary"):
            summary = res.stage_summary()
        else:
            summary = ",".join(f"{_field(s, 'stage')}={_field(s, 'status')}" for s in _field(res, "stages") or [])
        if status == "errored":
            err = _field(res, "error")
            raise ProviderError(f"Cognee improve failed: status=errored stages: {summary or 'n/a'}"
                                f"{'; ' + self._scrub(err)[:160] if err else ''}")
        return {"called": True, "status": str(status),
                "detail": f"cognee.improve(dataset={ds}, session_ids={[session_id] if session_id else []}) "
                          f"stages: {summary or 'n/a'}"}

    async def _a_forget(self, tenant_id: str, ds: str) -> dict:
        user = await self._a_tenant_user(tenant_id, create=False)
        if user is None:
            return {"status": "not_found"}
        try:
            return await self._sdk.cognee.forget(dataset=ds, user=user)
        except Exception as e:  # noqa: BLE001
            if "DatasetNotFoundError" in _exc_names(e):
                return {"status": "not_found"}
            raise

    async def _a_session_note(self, tenant_id: str, ds: str, session_id: str, text: str) -> str:
        user = await self._a_tenant_user(tenant_id)
        res = await self._sdk.cognee.remember(text, dataset_name=ds, session_id=session_id,
                                              self_improvement=False, user=user)
        status = _field(res, "status")
        if status != "session_stored":
            raise ProviderError(f"Cognee session_note failed: status={status!r}")
        return f"cognee.remember(session_id={session_id}, self_improvement=False) status=session_stored dataset={ds}"

    async def _a_probe(self) -> int:
        sdk = self._sdk
        if self._probe_user is None:
            user = await sdk.get_user_by_email(_PROBE_EMAIL)
            if user is None:
                try:
                    user = await sdk.create_user(email=_PROBE_EMAIL, password=None)
                except Exception as e:  # noqa: BLE001
                    if "UserAlreadyExists" not in _exc_names(e):
                        raise
                    user = await sdk.get_user_by_email(_PROBE_EMAIL)
            self._probe_user = user
        return len(await sdk.cognee.datasets.list_datasets(user=self._probe_user) or [])

    # ------------------------------------------------------------------ health probes

    def _probe(self, base: dict, deadline: float) -> dict:
        if self.backend == "cloud":
            try:
                resp = self._client().get("/api/v1/datasets/", timeout=max(0.3, deadline - time.monotonic()))
            except Exception as e:  # noqa: BLE001
                msg = self._scrub(_short(e, 160))
                self._record_err("health probe", msg)
                return {**base, "mode": "ERROR", "detail": f"probe GET /api/v1/datasets failed: {msg}"}
            if resp.status_code == 200:
                self._record_ok("probe")
                return {**base, "mode": "LIVE", "detail": self._live_detail(self._last_ok, None, time.monotonic())}
            msg = str(self._http_error("health probe", resp))
            self._record_err("health probe", msg)
            return {**base, "mode": "ERROR", "detail": msg[:300]}

        init = self._sdk_start_init()
        try:
            init.result(timeout=max(0.05, deadline - time.monotonic()))
        except (Exception, cf.CancelledError) as e:  # noqa: BLE001
            if isinstance(e, TimeoutError) and not init.done():
                return {**base, "mode": "ERROR",
                        "detail": "not yet verified: cognee SDK warming up (import + setup() on its loop thread)"}
            msg = f"cognee SDK initialisation failed: {self._scrub(_short(e, 160))}"
            self._record_err("init", msg)
            return {**base, "mode": "ERROR", "detail": msg}
        fut = self._runner.submit(self._a_probe)
        try:
            fut.result(timeout=max(0.3, deadline - time.monotonic()))
        except (Exception, cf.CancelledError) as e:  # noqa: BLE001
            if isinstance(e, TimeoutError) and not fut.done():
                fut.cancel()
                return {**base, "mode": "ERROR", "detail": "not yet verified: list_datasets probe exceeded the health budget"}
            msg = f"list_datasets probe failed: {self._scrub(_short(e, 160))}"
            self._record_err("health probe", msg)
            return {**base, "mode": "ERROR", "detail": msg}
        self._record_ok("probe")
        return {**base, "mode": "LIVE", "detail": self._live_detail(self._last_ok, None, time.monotonic())}
