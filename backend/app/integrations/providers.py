"""Provider registry: picks LIVE sponsor adapters when configured, otherwise labelled LOCAL fallbacks.

Health is reported truthfully: a LOCAL fallback never claims to be the sponsor provider.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from app.config import get_settings
from app.integrations.base import MemoryProvider, ReasoningProvider, SandboxProvider
from app.integrations.deterministic_reasoner import DeterministicReasoner
from app.integrations.local_providers import LocalMemoryProvider, LocalSubprocessSandboxProvider

log = logging.getLogger("rewind.providers")
_lock = threading.Lock()
_memory: MemoryProvider | None = None
_sandbox: SandboxProvider | None = None
_reasoning: ReasoningProvider | None = None
_market = None
_decision_gate = None
_fallback_reasoner = DeterministicReasoner(reason="used only when the live reasoning call fails")
_init_errors: dict[str, str] = {}
BREAKER_COOLDOWN_S = 90.0
_breaker_until = 0.0
_breaker_reason = ""


def _build_memory() -> MemoryProvider:
    s = get_settings()
    if s.memory_provider != "cognee" or s.cognee_mode == "off":
        return LocalMemoryProvider(reason=f"MEMORY_PROVIDER={s.memory_provider}")
    has_cloud = bool(s.cognee_api_key and s.cognee_base_url)
    has_sdk_llm = bool(s.gemini_api_key)
    if not (has_cloud or has_sdk_llm):
        return LocalMemoryProvider(reason="Cognee UNCONFIGURED: set COGNEE_API_KEY+COGNEE_BASE_URL (cloud) or GEMINI_API_KEY (self-hosted SDK)")
    try:
        from app.integrations.cognee_adapter import CogneeMemoryProvider  # noqa: WPS433

        return CogneeMemoryProvider(s)
    except Exception as e:  # noqa: BLE001
        _init_errors["memory"] = f"{type(e).__name__}: {e}"
        log.exception("Cognee adapter failed to initialise")
        return LocalMemoryProvider(reason=f"Cognee ERROR at init: {type(e).__name__}: {str(e)[:120]}")


def _build_sandbox() -> SandboxProvider:
    s = get_settings()
    if s.sandbox_provider != "archil":
        return LocalSubprocessSandboxProvider(reason=f"SANDBOX_PROVIDER={s.sandbox_provider}")
    if not (s.archil_api_key and s.archil_region):
        return LocalSubprocessSandboxProvider(reason="Archil UNCONFIGURED: set ARCHIL_API_KEY and ARCHIL_REGION")
    try:
        from app.integrations.archil_adapter import ArchilSandboxProvider  # noqa: WPS433

        return ArchilSandboxProvider(s)
    except Exception as e:  # noqa: BLE001
        _init_errors["sandbox"] = f"{type(e).__name__}: {e}"
        log.exception("Archil adapter failed to initialise")
        return LocalSubprocessSandboxProvider(reason=f"Archil ERROR at init: {type(e).__name__}: {str(e)[:120]}")


def _build_reasoning() -> ReasoningProvider:
    s = get_settings()
    if s.reasoning_provider != "gemini":
        return DeterministicReasoner(reason=f"REASONING_PROVIDER={s.reasoning_provider}")
    if not s.gemini_api_key:
        return DeterministicReasoner(reason="Gemini UNCONFIGURED: set GEMINI_API_KEY")
    try:
        from app.integrations.gemini_adapter import GeminiReasoner  # noqa: WPS433

        return GeminiReasoner(s)
    except Exception as e:  # noqa: BLE001
        _init_errors["reasoning"] = f"{type(e).__name__}: {e}"
        log.exception("Gemini adapter failed to initialise")
        return DeterministicReasoner(reason=f"Gemini ERROR at init: {type(e).__name__}: {str(e)[:120]}")


def memory() -> MemoryProvider:
    global _memory
    with _lock:
        if _memory is None:
            _memory = _build_memory()
        return _memory


def sandbox() -> SandboxProvider:
    global _sandbox
    with _lock:
        if _sandbox is None:
            _sandbox = _build_sandbox()
        return _sandbox


def reasoning() -> ReasoningProvider:
    global _reasoning
    with _lock:
        if _reasoning is None:
            _reasoning = _build_reasoning()
        return _reasoning


def set_providers(memory_p: MemoryProvider | None = None, sandbox_p: SandboxProvider | None = None,
                  reasoning_p: ReasoningProvider | None = None) -> None:
    """Test hook / explicit override."""
    global _memory, _sandbox, _reasoning
    with _lock:
        if memory_p is not None:
            _memory = memory_p
        if sandbox_p is not None:
            _sandbox = sandbox_p
        if reasoning_p is not None:
            _reasoning = reasoning_p


def _build_market():
    from app.integrations.market_data import LocalMarketData

    s = get_settings()
    if s.market_data_provider != "nimble":
        return LocalMarketData(reason=f"MARKET_DATA_PROVIDER={s.market_data_provider}")
    if not s.nimble_api_key:
        return LocalMarketData(reason="Nimble UNCONFIGURED: set NIMBLE_API_KEY")
    try:
        from app.integrations.nimble_adapter import NimbleMarketData  # noqa: WPS433

        return NimbleMarketData(s)
    except Exception as e:  # noqa: BLE001
        _init_errors["market"] = f"{type(e).__name__}: {e}"
        log.exception("Nimble adapter failed to initialise")
        return LocalMarketData(reason=f"Nimble ERROR at init: {type(e).__name__}: {str(e)[:120]}")


def market_data():
    global _market
    with _lock:
        if _market is None:
            _market = _build_market()
        return _market


def set_market_provider(p) -> None:
    """Test hook / explicit override."""
    global _market
    with _lock:
        _market = p


def decision_gate():
    """Gemini Decision 1 advisory gate (escalation-only).  UNCONFIGURED without GEMINI_API_KEY."""
    global _decision_gate
    from app.integrations.gemini_decisions import DecisionGate

    with _lock:
        if _decision_gate is None:
            s = get_settings()
            key = s.gemini_api_key if s.reasoning_provider == "gemini" else ""
            _decision_gate = DecisionGate(key)
        return _decision_gate


def set_decision_gate(g) -> None:
    global _decision_gate
    with _lock:
        _decision_gate = g


def reason(method: str, ctx: dict[str, Any]) -> tuple[Any, dict]:
    """Call a reasoning method on the configured provider; on failure fall back to the deterministic
    reasoner for that call only and report it honestly in the provenance."""
    global _breaker_until, _breaker_reason
    p = reasoning()
    t0 = time.perf_counter()
    if not isinstance(p, DeterministicReasoner) and time.monotonic() < _breaker_until:
        # Circuit open after a timeout / rate limit: do not wait on the live model again; label the fallback.
        out = getattr(_fallback_reasoner, method)(ctx)
        return out, {"provider": _fallback_reasoner.name, "mode": "LOCAL", "model": _fallback_reasoner.model,
                     "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "fallback": True,
                     "error": f"{p.name}: circuit open for {_breaker_until - time.monotonic():.0f}s after: {_breaker_reason}"}
    try:
        out = getattr(p, method)(ctx)
        return out, {"provider": p.name, "mode": p.mode, "model": getattr(p, "model", ""),
                     "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "fallback": False}
    except Exception as e:  # noqa: BLE001
        if isinstance(p, DeterministicReasoner):
            raise
        log.warning("reasoning.%s failed on %s: %s — using deterministic fallback", method, p.name, e)
        low = str(e).lower()
        if any(k in low for k in ("timeout", "timed out", "deadline", "429", "rate", "503", "unavailable", "resource_exhausted")):
            _breaker_until = time.monotonic() + BREAKER_COOLDOWN_S
            _breaker_reason = f"{type(e).__name__}: {str(e)[:120]}"
        out = getattr(_fallback_reasoner, method)(ctx)
        return out, {"provider": _fallback_reasoner.name, "mode": "LOCAL", "model": _fallback_reasoner.model,
                     "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "fallback": True,
                     "error": f"{p.name}: {type(e).__name__}: {str(e)[:200]}"}


def _safe(fn: Callable[[], dict], name: str) -> dict:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return {"name": name, "mode": "ERROR", "target": "", "detail": f"{type(e).__name__}: {str(e)[:160]}"}


def providers_health() -> dict:
    from app.integrations.mongodb_adapter import health_check as db_health

    return {
        "database": _safe(db_health, "mongodb"),
        "memory": _safe(lambda: memory().health_check(), "memory"),
        "sandbox": _safe(lambda: sandbox().health_check(), "sandbox"),
        "reasoning": _safe(lambda: reasoning().health_check(), "reasoning"),
        "market_data": _safe(lambda: market_data().health_check(), "market_data"),
        "decision_gate": _safe(lambda: decision_gate().health_check(), "decision_gate"),
    }
