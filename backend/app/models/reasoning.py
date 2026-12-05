"""Structured reasoning schemas shared by the Gemini adapter and the deterministic reasoner.

Kept deliberately flat (no dict fields, no discriminated unions, string enums only) so the
JSON schema is accepted by Gemini structured output.  Every model output is validated
again by trusted backend code before it can influence financial state.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

OperationType = Literal[
    "REVERSE_ALLOCATION",
    "APPLY_PAYMENT",
    "CANCEL_PENDING_REMINDER",
    "RECALCULATE_FORECAST",
    "REQUEST_CLARIFICATION",
    "REQUEST_APPROVAL",
    "PROPOSE_REFUND",
]


class Operation(BaseModel):
    type: OperationType
    allocation_id: Optional[str] = None
    payment_id: Optional[str] = None
    invoice_id: Optional[str] = None
    amount_cents: Optional[int] = None
    collection_action_id: Optional[str] = None
    reason: Optional[str] = None

    def to_op(self) -> dict:
        d = {"type": self.type}
        for k in ("allocation_id", "payment_id", "invoice_id", "amount_cents", "collection_action_id", "reason"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        return d


class Investigation(BaseModel):
    summary: str = Field(description="2-3 sentence explanation of what went wrong, grounded in evidence IDs")
    suspected_cause: str
    suspected_memory_ids: list[str] = Field(default_factory=list)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    affected_entity_ids: list[str] = Field(default_factory=list)
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    uncertainties: list[str] = Field(default_factory=list)


class RecoveryPlanProposal(BaseModel):
    strategy_name: str
    rationale: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    suspected_memory_ids: list[str] = Field(default_factory=list)
    operations: list[Operation]
    estimated_operational_cost_cents: int = 0
    uncertainties: list[str] = Field(default_factory=list)


class RecoveryPlanSet(BaseModel):
    plans: list[RecoveryPlanProposal]


class AllocationDecision(BaseModel):
    decision: Literal["APPLY", "HOLD_UNAPPLIED"]
    invoice_id: Optional[str] = None
    request_clarification: bool = False
    memory_ids_used: list[str] = Field(default_factory=list)
    ignored_memory_ids: list[str] = Field(default_factory=list)
    evidence_ids_used: list[str] = Field(default_factory=list)
    rationale: str


class LessonDraft(BaseModel):
    lesson: str = Field(description="One concise, scoped, actionable lesson for future agents")
    applies_to: str = Field(description="Scope of applicability, e.g. customer + situation")
    customer_id: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    invalidated_memory_ids: list[str] = Field(default_factory=list)


class PlanSelectionExplanation(BaseModel):
    explanation: str
    rejected: list[str] = Field(default_factory=list, description="One short reason per rejected plan, prefixed with its label")
