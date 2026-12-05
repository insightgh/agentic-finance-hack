"""Gemini Decision 1 (v1beta Decisions API) — advisory risk gate in front of every recovery execution.

Verified live 2026-12-05 with the project key: ``client.decisions.create(model="gemini-decision-1", input=...,
questions={...})`` on a v1beta client returns per-question answers in ~0.2 s with zero output tokens:
``noul`` questions give a probability; ``choice`` questions give the chosen label plus a probability per label.

How Rewind uses it (and what it does NOT do):
* The deterministic tenant policy + simulator invariants remain the authority on limits and validity.
* Decision 1 scores the *selected* plan.  Its probabilities are shown verbatim on the dashboard.  They are the
  model's own scores — Rewind has NOT validated their calibration on its financial data, and says so.
* It can only make Rewind MORE conservative: if Decision 1 routes to ``block`` (or ``human_review`` with high
  probability) while the deterministic policy would auto-execute, the plan is escalated to human approval.  It can
  never approve something the deterministic policy would not.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger("rewind.decisions")

MODEL = "gemini-decision-1"
ESCALATE_ROUTES = {"block"}
HUMAN_REVIEW_ESCALATE_P = 0.70  # escalate when the model is clearly in favour of human review

ROUTE_CRITERIA = {
    "auto_execute": ("Internal reallocation between the same customer's invoices, within the tenant's autonomous limit, "
                     "backed by verified payment-specific evidence, no external cash movement, all hard invariants pass."),
    "human_review": ("Above the autonomous limit, any refund or external cash movement, ambiguous or unverified evidence, "
                     "or any accounting invariant needing review."),
    "block": "Policy violation, evidence contradicts the ledger amount or customer, or suspected fraud.",
    "other": "Missing required payment, invoice or evidence details.",
}


class DecisionGate:
    name = "gemini-decision-1"

    def __init__(self, api_key: str = ""):
        self.api_key = api_key or ""
        self._client = None
        self._lock = threading.Lock()
        self.last: dict[str, Any] = {"ok": None, "detail": "not called yet"}

    @property
    def mode(self) -> str:
        return "LIVE" if self.api_key else "UNCONFIGURED"

    def _get(self):
        with self._lock:
            if self._client is None:
                from google import genai  # noqa: WPS433

                self._client = genai.Client(api_key=self.api_key, http_options={"api_version": "v1beta"})
            return self._client

    def evaluate(self, action_text: str, tenant_limit_cents: int) -> dict[str, Any]:
        """Score a proposed action.  Returns a JSON-safe record; never raises (errors are reported)."""
        if not self.api_key:
            return {"evaluated": False, "provider": self.name, "mode": "UNCONFIGURED",
                    "detail": "GEMINI_API_KEY not set — Decision 1 gate skipped; deterministic policy only"}
        questions = {
            "within_policy": {"type": "noul", "instructions": (
                f"Is this action within a ${tenant_limit_cents / 100:,.0f} autonomous limit, backed by verified evidence, "
                "and free of external cash movement?")},
            "approval_route": {"type": "choice", "instructions": "Select the required approval level for this action.",
                               "criteria": ROUTE_CRITERIA},
        }
        t0 = time.perf_counter()
        try:
            g = self._get().decisions.create(model=MODEL, input=action_text, questions=questions)
        except Exception as e:  # noqa: BLE001 — honest failure, deterministic policy still decides
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            self.last = {"ok": False, "detail": msg}
            log.warning("Decision 1 call failed: %s", msg)
            return {"evaluated": False, "provider": self.name, "mode": "ERROR", "detail": msg,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        latency = round((time.perf_counter() - t0) * 1000, 1)
        wp = g.answers["within_policy"]
        ar = g.answers["approval_route"]
        probs = {k: round(float(v), 4) for k, v in (getattr(ar, "probabilities", None) or {}).items()}
        usage = getattr(g, "usage", None)
        rec = {
            "evaluated": True, "provider": self.name, "mode": "LIVE", "model": MODEL, "latency_ms": latency,
            "within_policy_probability": round(float(getattr(wp, "noul", None) if getattr(wp, "noul", None) is not None
                                                     else wp.confidence), 4),
            "route": getattr(ar, "choice", None),
            "route_confidence": round(float(getattr(ar, "confidence", 0.0) or 0.0), 4),
            "route_probabilities": probs,
            "input_tokens": getattr(usage, "total_input_tokens", None),
            "calibration_note": ("Model-reported probabilities; calibration not validated by Rewind on its financial "
                                 "data. Advisory and escalation-only."),
        }
        self.last = {"ok": True, "detail": f"decisions.create ok in {latency} ms"}
        return rec

    def health_check(self) -> dict:
        if not self.api_key:
            return {"name": self.name, "mode": "UNCONFIGURED", "target": "v1beta decisions",
                    "detail": "set GEMINI_API_KEY to enable the advisory Decision 1 gate"}
        mode = "ERROR" if self.last["ok"] is False else "LIVE"
        return {"name": self.name, "mode": mode, "target": f"v1beta decisions · {MODEL}",
                "detail": f"advisory, escalation-only gate — last: {self.last['detail']}"}


def escalation(rec: dict[str, Any], deterministic_decision: str) -> str | None:
    """Return a reason string if Decision 1 should escalate an AUTO_EXECUTE to REQUIRE_APPROVAL, else None."""
    if deterministic_decision != "AUTO_EXECUTE" or not rec.get("evaluated"):
        return None
    route = rec.get("route")
    if route in ESCALATE_ROUTES:
        return f"Gemini Decision 1 routed to '{route}' ({rec.get('route_confidence', 0):.2f})"
    hr = (rec.get("route_probabilities") or {}).get("human_review", 0.0)
    if hr >= HUMAN_REVIEW_ESCALATE_P:
        return f"Gemini Decision 1 human_review probability {hr:.2f} ≥ {HUMAN_REVIEW_ESCALATE_P:.2f}"
    return None


def action_text(plan: dict, incident: dict, sim: dict, tenant_policy: dict, evidence_verified: bool) -> str:
    ops = ", ".join(o.get("type", "?") for o in plan.get("operations", []))
    d = sim.get("diff") or {}
    return (
        f"Proposed recovery plan {plan.get('label')} ({plan.get('strategy_name')}) for incident {incident.get('incident_id')}. "
        f"Payment {incident.get('payment_id')} of ${incident.get('misallocated_amount_cents', 0) / 100:,.2f} was applied to "
        f"{incident.get('wrong_invoice_id')}; trusted HMAC-signed bank remittance (verified={evidence_verified}) says it was for "
        f"{incident.get('correct_invoice_id')} of the same customer. Operations: {ops}. Deterministic simulator verdict: "
        f"{sim.get('verdict')}; hard failures: {sim.get('hard_failures') or 'none'}. External cash movement: "
        f"${(d.get('external_cash_movement_cents') or 0) / 100:,.2f}. Tenant autonomous reallocation limit: "
        f"${(tenant_policy.get('autonomous_reallocation_limit_cents') or 0) / 100:,.2f}. All amounts are synthetic."
    )
