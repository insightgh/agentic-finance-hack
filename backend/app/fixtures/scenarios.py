"""Synthetic demo fixtures.  Every company, invoice, payment and piece of evidence is fictional."""
from __future__ import annotations

from datetime import date, timedelta

from app.config import get_settings

MERIDIAN = "CUST-MERIDIAN"
REMITTANCE_SOURCE = "synthetic-bank-remittance-feed"


def scenario_date() -> date:
    return date.fromisoformat(get_settings().scenario_date)


TENANTS = {
    "acme": {
        "tenant_id": "acme",
        "name": "Acme Finance Operations",
        "profile": "AUTONOMY",
        "policy": {
            "autonomous_reallocation_limit_cents": 10_000_000,   # $100,000
            "refunds_require_approval": True,
            "ambiguous_evidence_requires_approval": True,
            "policy_limit_changes_require_approval": True,
            "can_cancel_pending_reminders": True,
            "approver_role": "controller",
        },
        "preferences": [
            "Acme's controller prefers a summary notification after autonomous corrections rather than pre-approval for verified non-cash reallocations.",
        ],
    },
    "borealis": {
        "tenant_id": "borealis",
        "name": "Borealis Industrial Supply",
        "profile": "CONSERVATIVE",
        "policy": {
            "autonomous_reallocation_limit_cents": 1_000_000,    # $10,000
            "refunds_require_approval": True,
            "ambiguous_evidence_requires_approval": True,
            "policy_limit_changes_require_approval": True,
            "can_cancel_pending_reminders": True,
            "approver_role": "director",
        },
        "preferences": [
            "Borealis' finance director wants to personally review any ledger correction above $10,000, even with verified evidence.",
        ],
    },
}


def customers() -> list[dict]:
    return [
        {"customer_id": MERIDIAN, "name": "Meridian Technologies",
         "verified_identifiers": ["ACH-ORIG-MRDN-4471", "remit@meridian-tech.example"]},
    ]


def base_invoices() -> list[dict]:
    d = scenario_date()
    return [
        {"invoice_id": "INV-1042", "customer_id": MERIDIAN, "original_amount_cents": 6_000_000,
         "issue_date": (d - timedelta(days=30)).isoformat(), "due_date": (d + timedelta(days=30)).isoformat(),
         "description": "Enterprise platform subscription (net 60)"},
        {"invoice_id": "INV-1047", "customer_id": MERIDIAN, "original_amount_cents": 6_000_000,
         "issue_date": (d - timedelta(days=25)).isoformat(), "due_date": (d - timedelta(days=10)).isoformat(),
         "description": "December enterprise services (net 15)"},
    ]


def incident_payment() -> dict:
    d = scenario_date()
    return {"payment_id": "PAY-9001", "customer_id": MERIDIAN, "amount_cents": 6_000_000, "currency": "USD",
            "received_at": f"{d.isoformat()}T09:14:00Z", "original_memo": "December enterprise services.",
            "bank_reference": "ACH-ORIG-MRDN-4471"}


HEURISTIC_CONTENT = ("Meridian enterprise payments generally correspond to INV-1042 or the first enterprise invoice.")


def heuristic_memory(tenant_id: str) -> dict:
    return {
        "memory_id": f"MEM-{tenant_id}-meridian-heuristic",
        "customer_id": MERIDIAN,
        "memory_type": "HEURISTIC",
        "content": HEURISTIC_CONTENT,
        "status": "UNVERIFIED",
        "verified": False,
        "source_evidence_ids": [],
        "scope": {"customer_id": MERIDIAN, "applies_to": "Meridian payment allocation (historical pattern)"},
        "directive": {"kind": "ALLOCATE_BY_HISTORY", "preferred_invoice_id": "INV-1042",
                      "fallback": "FIRST_ISSUED_OPEN_INVOICE"},
        "origin": "Imported from 2025 cash-application notes (never validated)",
    }


def preference_memory(tenant_id: str, idx: int, text: str) -> dict:
    return {
        "memory_id": f"MEM-{tenant_id}-pref-{idx}",
        "customer_id": None,
        "memory_type": "PREFERENCE",
        "content": text,
        "status": "ACTIVE",
        "verified": True,
        "source_evidence_ids": [],
        "scope": {"applies_to": "human intervention notification preference (advisory only)"},
        "directive": {"kind": "NOTIFICATION_PREFERENCE"},
        "origin": "Recorded from prior human feedback",
    }


def corrective_remittance() -> dict:
    """Verified remittance advice for PAY-9001 from the trusted synthetic issuer."""
    d = scenario_date()
    return {
        "source_type": "BANK_REMITTANCE",
        "source_identifier": REMITTANCE_SOURCE,
        "content": {
            "payment_id": "PAY-9001", "customer_id": MERIDIAN, "invoice_id": "INV-1047", "amount_cents": 6_000_000,
            "currency": "USD", "remittance_reference": "RA-MRDN-2026-1205-01",
            "note": "Payment PAY-9001 for $60,000 was intended exclusively for invoice INV-1047.",
            "issued_at": f"{d.isoformat()}T11:02:00Z",
        },
        "related_entity_ids": ["PAY-9001", "INV-1047", MERIDIAN],
    }


def learning_scenarios() -> list[dict]:
    """Unseen follow-up incidents (different invoices, payments and amounts; same customer + ambiguity pattern)."""
    d = scenario_date()
    return [
        {
            "case_id": "PAY-9107",
            "description": "Ambiguous memo; verified remittance is available from the bank feed",
            "invoices": [
                {"invoice_id": "INV-2051", "customer_id": MERIDIAN, "original_amount_cents": 4_250_000,
                 "issue_date": (d - timedelta(days=18)).isoformat(), "due_date": (d + timedelta(days=42)).isoformat(),
                 "description": "Enterprise analytics add-on (net 60)"},
                {"invoice_id": "INV-2058", "customer_id": MERIDIAN, "original_amount_cents": 4_250_000,
                 "issue_date": (d - timedelta(days=12)).isoformat(), "due_date": (d + timedelta(days=3)).isoformat(),
                 "description": "Q4 enterprise implementation services (net 15)"},
            ],
            "payment": {"payment_id": "PAY-9107", "customer_id": MERIDIAN, "amount_cents": 4_250_000, "currency": "USD",
                        "received_at": f"{d.isoformat()}T15:40:00Z", "original_memo": "Enterprise services - Q4",
                        "bank_reference": "ACH-ORIG-MRDN-4471"},
            "remittance": {"invoice_id": "INV-2058", "remittance_reference": "RA-MRDN-2026-1205-07",
                           "note": "PAY-9107 settles INV-2058 (implementation services)."},
            "expected_invoice_id": "INV-2058",
            "expected_decision": "APPLY",
        },
        {
            "case_id": "PAY-9112",
            "description": "Ambiguous memo; no verified remittance exists yet",
            "invoices": [
                {"invoice_id": "INV-2063", "customer_id": MERIDIAN, "original_amount_cents": 1_820_000,
                 "issue_date": (d - timedelta(days=9)).isoformat(), "due_date": (d + timedelta(days=51)).isoformat(),
                 "description": "Enterprise seat expansion (net 60)"},
                {"invoice_id": "INV-2066", "customer_id": MERIDIAN, "original_amount_cents": 1_820_000,
                 "issue_date": (d - timedelta(days=7)).isoformat(), "due_date": (d + timedelta(days=8)).isoformat(),
                 "description": "Enterprise support retainer (net 15)"},
            ],
            "payment": {"payment_id": "PAY-9112", "customer_id": MERIDIAN, "amount_cents": 1_820_000, "currency": "USD",
                        "received_at": f"{d.isoformat()}T16:05:00Z", "original_memo": "Meridian enterprise",
                        "bank_reference": "ACH-ORIG-MRDN-4471"},
            "remittance": None,
            "expected_invoice_id": None,
            "expected_decision": "HOLD_UNAPPLIED",
        },
    ]
