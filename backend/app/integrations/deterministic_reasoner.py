"""LOCAL deterministic reasoner.

Used when Gemini is not configured or fails after bounded retries.  It is labelled
`deterministic-reasoner` (mode LOCAL) everywhere it appears.  It produces the same
structured objects as the Gemini adapter so the rest of the pipeline is identical.
"""
from __future__ import annotations

from typing import Any

from app.integrations.base import ReasoningProvider
from app.models.reasoning import (
    AllocationDecision,
    Investigation,
    LessonDraft,
    Operation,
    PlanSelectionExplanation,
    RecoveryPlanProposal,
    RecoveryPlanSet,
)


def _usd(cents: int) -> str:
    return f"${cents / 100:,.2f}".replace(".00", "")


class DeterministicReasoner(ReasoningProvider):
    name = "deterministic-reasoner"
    mode = "LOCAL"
    model = "rules-v1"

    def __init__(self, reason: str = "Gemini not configured"):
        self.reason = reason

    # ------------------------------------------------------------------ investigate
    def investigate(self, ctx: dict[str, Any]) -> Investigation:
        c = ctx["contradiction"]
        ev = ctx["verified_evidence"]
        action = ctx.get("original_action") or {}
        mems = [m for m in ctx.get("retrieved_memories", []) if m.get("memory_id") in set(action.get("memory_ids", []))]
        heur = [m for m in mems if m.get("memory_type") == "HEURISTIC" or not m.get("verified", False)]
        suspect_ids = [m["memory_id"] for m in heur] or list(action.get("memory_ids", []))
        mem_txt = f" memory {suspect_ids[0]} (\"{heur[0]['content'][:110]}\")" if heur else " an unverified customer memory"
        return Investigation(
            summary=(
                f"Verified remittance {ev['evidence_id']} states {ctx['payment']['payment_id']} "
                f"({_usd(ctx['payment']['amount_cents'])}) was intended for {c['verified_value']}, but allocation "
                f"{ctx['current_allocation']['allocation_id']} applied it to {c['current_value']}. "
                f"Accounting decision {action.get('action_id', '?')} relied on{mem_txt} instead of payment-specific evidence."
            ),
            suspected_cause=(
                "An outdated, unverified allocation heuristic was treated as an accounting rule for an ambiguous "
                "payment memo; no verified remittance was consulted before allocating."
            ),
            suspected_memory_ids=suspect_ids,
            supporting_evidence_ids=[ev["evidence_id"]] + list(action.get("evidence_ids", [])),
            affected_entity_ids=list(ctx.get("affected_entities", [])),
            confidence="HIGH" if ev.get("verified") else "LOW",
            uncertainties=[] if ev.get("verified") else ["Corrective evidence is not verified by a trusted issuer"],
        )

    # ------------------------------------------------------------------ plans
    def propose_plans(self, ctx: dict[str, Any]) -> RecoveryPlanSet:
        pay = ctx["payment"]
        wrong = ctx["wrong_allocation"]
        vinv = ctx["verified_invoice_id"]
        amt = wrong["amount_cents"]
        ev_ids = ctx.get("evidence_ids", [])
        mem_ids = ctx.get("suspected_memory_ids", [])
        pending = [c for c in ctx.get("pending_collection_actions", []) if c["invoice_id"] == vinv and c["status"] == "PENDING"]
        plans = [
            RecoveryPlanProposal(
                strategy_name="Naive reallocation",
                rationale=f"Apply {pay['payment_id']} directly to {vinv} as the evidence states, leaving the existing allocation in place.",
                supporting_evidence_ids=ev_ids, suspected_memory_ids=mem_ids,
                operations=[Operation(type="APPLY_PAYMENT", payment_id=pay["payment_id"], invoice_id=vinv, amount_cents=amt)],
                estimated_operational_cost_cents=500,
                uncertainties=["Does not address the existing allocation; may allocate the payment twice."],
            ),
            RecoveryPlanProposal(
                strategy_name="Compensating correction",
                rationale=(
                    f"Reverse {wrong['allocation_id']} with a compensating entry, apply the same payment to {vinv}, "
                    f"cancel dependent pending reminders on {vinv}, and recompute the receivables forecast. No cash moves."
                ),
                supporting_evidence_ids=ev_ids, suspected_memory_ids=mem_ids,
                operations=[
                    Operation(type="REVERSE_ALLOCATION", allocation_id=wrong["allocation_id"]),
                    Operation(type="APPLY_PAYMENT", payment_id=pay["payment_id"], invoice_id=vinv, amount_cents=amt),
                    *[Operation(type="CANCEL_PENDING_REMINDER", collection_action_id=c["collection_action_id"]) for c in pending],
                    Operation(type="RECALCULATE_FORECAST"),
                ],
                estimated_operational_cost_cents=1100,
            ),
            RecoveryPlanProposal(
                strategy_name="Refund and recollect",
                rationale=(
                    f"Reverse the allocation, return {_usd(amt)} to the customer and request a fresh payment explicitly "
                    f"referencing {vinv}."
                ),
                supporting_evidence_ids=ev_ids, suspected_memory_ids=mem_ids,
                operations=[
                    Operation(type="REVERSE_ALLOCATION", allocation_id=wrong["allocation_id"]),
                    Operation(type="PROPOSE_REFUND", payment_id=pay["payment_id"], amount_cents=amt),
                    Operation(type="REQUEST_APPROVAL", reason="External refund requires human approval"),
                    Operation(type="RECALCULATE_FORECAST"),
                ],
                estimated_operational_cost_cents=0,
                uncertainties=["Creates unnecessary external cash movement and customer friction."],
            ),
        ]
        return RecoveryPlanSet(plans=plans)

    # ------------------------------------------------------------------ allocation
    def decide_allocation(self, ctx: dict[str, Any]) -> AllocationDecision:
        """Rule interpreter over retrieved memory directives.

        legacy  : pre-Rewind behaviour — follows any retrieved heuristic as if it were a rule.
        guarded : Rewind behaviour — only ACTIVE, verified memories may steer; unverified ones cannot authorise.
        """
        pay = ctx["payment"]
        cands = ctx["candidate_invoices"]
        mode = ctx.get("mode", "guarded")
        memo = (pay.get("original_memo") or "").upper()
        mems = ctx.get("memories", [])
        usable = [m for m in mems if m.get("status") in ("ACTIVE", "UNVERIFIED")] if mode == "legacy" else \
                 [m for m in mems if m.get("status") == "ACTIVE" and m.get("can_authorize")]
        ignored = [m["memory_id"] for m in mems if m not in usable and m.get("memory_id")]

        # 1. explicit invoice reference in the memo is always sufficient
        for inv in cands:
            if inv["invoice_id"].upper() in memo:
                return AllocationDecision(decision="APPLY", invoice_id=inv["invoice_id"], ignored_memory_ids=ignored,
                                          rationale=f"Payment memo explicitly references {inv['invoice_id']}.")
        # 2. verified remittance evidence (looked up because a lesson told the agent to)
        rem = ctx.get("verified_remittance")
        lesson = next((m for m in usable if (m.get("directive") or {}).get("kind") == "REQUIRE_VERIFIED_REMITTANCE"), None)
        if lesson is not None:
            if rem and rem.get("verified") and any(i["invoice_id"] == rem["content"]["invoice_id"] for i in cands):
                return AllocationDecision(
                    decision="APPLY", invoice_id=rem["content"]["invoice_id"], memory_ids_used=[lesson["memory_id"]],
                    ignored_memory_ids=ignored, evidence_ids_used=[rem["evidence_id"]],
                    rationale=(f"Learned lesson {lesson['memory_id']} requires verified remittance for this customer; "
                               f"verified remittance {rem['evidence_id']} names {rem['content']['invoice_id']}."))
            return AllocationDecision(
                decision="HOLD_UNAPPLIED", request_clarification=True, memory_ids_used=[lesson["memory_id"]],
                ignored_memory_ids=ignored,
                rationale=(f"Learned lesson {lesson['memory_id']}: ambiguous memo and no verified remittance; "
                           "hold as unapplied cash and request clarification."))
        # 3. heuristics (legacy follows them; guarded never lets an unverified heuristic authorise)
        heur = next((m for m in usable if (m.get("directive") or {}).get("kind") == "ALLOCATE_BY_HISTORY"), None)
        matching = [i for i in cands if i["outstanding_amount_cents"] == pay["amount_cents"]]
        if heur is not None:
            d = heur["directive"]
            pref = d.get("preferred_invoice_id")
            target = next((i for i in matching if i["invoice_id"] == pref), None)
            if target is None and matching:
                target = sorted(matching, key=lambda i: (i["issue_date"], i["invoice_id"]))[0]
            if target is not None:
                return AllocationDecision(
                    decision="APPLY", invoice_id=target["invoice_id"], memory_ids_used=[heur["memory_id"]],
                    ignored_memory_ids=ignored,
                    rationale=(f"Customer memory {heur['memory_id']} says enterprise payments correspond to "
                               f"{pref or 'the first enterprise invoice'}; applied to {target['invoice_id']}."))
        # 4. unique exact match
        if len(matching) == 1:
            return AllocationDecision(decision="APPLY", invoice_id=matching[0]["invoice_id"], ignored_memory_ids=ignored,
                                      rationale=f"Exactly one open invoice ({matching[0]['invoice_id']}) matches the amount.")
        return AllocationDecision(
            decision="HOLD_UNAPPLIED", request_clarification=True, ignored_memory_ids=ignored,
            rationale=(f"{len(matching)} open invoices match {_usd(pay['amount_cents'])} and no verified, payment-specific "
                       "evidence is available; holding as unapplied cash."))

    # ------------------------------------------------------------------ lesson
    def draft_lesson(self, ctx: dict[str, Any]) -> LessonDraft:
        name = ctx.get("customer_name", ctx["customer_id"])
        return LessonDraft(
            lesson=(
                f"For {name}, historical invoice allocation patterns are insufficient to determine payment allocation "
                "when remittance information is ambiguous. Prefer verified payment-specific remittance evidence. If "
                "multiple invoices match and verified evidence is unavailable, hold the allocation as unapplied cash and "
                "request clarification."
            ),
            applies_to=f"{name} ({ctx['customer_id']}) payments with ambiguous memos matching multiple open invoices",
            customer_id=ctx["customer_id"],
            supporting_evidence_ids=list(ctx.get("evidence_ids", [])),
            invalidated_memory_ids=list(ctx.get("invalidated_memory_ids", [])),
        )

    def explain_selection(self, ctx: dict[str, Any]) -> PlanSelectionExplanation:
        rejected = []
        for p in ctx["plans"]:
            if p["label"] == ctx.get("selected_label"):
                continue
            if p["verdict"] == "FAIL":
                rejected.append(f"{p['label']}: fails hard invariants ({', '.join(p['failed_checks'][:3])})")
            elif p.get("requires_approval"):
                rejected.append(f"{p['label']}: requires human approval and costs {_usd(p['estimated_cost_cents'])}")
            else:
                rejected.append(f"{p['label']}: higher estimated cost ({_usd(p['estimated_cost_cents'])})")
        sel = next((p for p in ctx["plans"] if p["label"] == ctx.get("selected_label")), None)
        expl = (f"Selected {sel['label']} ({sel['strategy_name']}): passes every hard invariant at the lowest cost "
                f"({_usd(sel['estimated_cost_cents'])}) with no external cash movement.") if sel else "No eligible plan."
        return PlanSelectionExplanation(explanation=expl, rejected=rejected)

    def health_check(self) -> dict:
        return {"name": self.name, "mode": self.mode, "target": "rule-based structured reasoner",
                "detail": f"LOCAL fallback — {self.reason}"}
