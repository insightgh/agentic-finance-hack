"""Reset + seed the synthetic demo tenants.  Only the known synthetic tenants can be reset."""
from __future__ import annotations

from app.fixtures import scenarios
from app.integrations import providers
from app.integrations.mongodb_adapter import TENANT_SCOPED, get_db, utcnow
from app.sim import rewind_sim as sim
from app.services import events, ledger
from app.services import evidence as evidence_svc
from app.services.memory_learning import seed_memory


class ResetError(ValueError):
    pass


def reset_tenant(tenant_id: str) -> dict:
    if tenant_id not in scenarios.TENANTS:
        raise ResetError(f"'{tenant_id}' is not a synthetic demo tenant")
    db = get_db()
    for coll in TENANT_SCOPED:
        db[coll].delete_many({"tenant_id": tenant_id})
    for key in list(db.counters.find({"_id": {"$regex": f"(^|:){tenant_id}(:|$)"}})):
        db.counters.delete_one({"_id": key["_id"]})
    try:
        providers.memory().reset_tenant(tenant_id)
    except Exception:  # noqa: BLE001 - best effort; registry is authoritative
        pass
    t = scenarios.TENANTS[tenant_id]
    now = utcnow()
    db.tenants.insert_one({"tenant_id": tenant_id, "name": t["name"], "profile": t["profile"], "status": "ACTIVE",
                           "state_version": 0, "synthetic": True, "created_at": now})
    db.policies.insert_one({"tenant_id": tenant_id, "policy_id": f"POL-{tenant_id}-v1", "version": 1, "status": "ACTIVE",
                            **t["policy"], "updated_at": now, "updated_by": "seed"})
    for c in scenarios.customers():
        db.customers.insert_one({"tenant_id": tenant_id, **c, "created_at": now})
    for inv in scenarios.base_invoices():
        issue_invoice(tenant_id, inv)
    from app.services import market_context

    holidays = market_context.pinned_for_snapshot(ledger.as_of()).get("fed_holidays")
    fc = sim.compute_forecast([{k: i[k] for k in ("invoice_id", "outstanding_amount_cents", "due_date")}
                               for i in db.invoices.find({"tenant_id": tenant_id})], ledger.as_of(), holidays)
    ledger.write_forecast(tenant_id, fc, "seed", basis_note="opening forecast")
    ledger.recompute_invoice_statuses(tenant_id)
    mem_results = [seed_memory(tenant_id, scenarios.heuristic_memory(tenant_id))]
    for i, text in enumerate(t["preferences"], 1):
        mem_results.append(seed_memory(tenant_id, scenarios.preference_memory(tenant_id, i, text)))
    ledger.bump_state_version(tenant_id)
    events.emit(tenant_id, "Synthetic demo environment reset", agent="system", type="reset",
                detail=(f"{t['name']} · 2 open Meridian invoices ($120,000 receivables) · memory seeded via "
                        f"{providers.memory().name} ({providers.memory().mode}): "
                        + ", ".join("ok" if r.get("ok") else f"FAILED {r.get('error', '')[:80]}" for r in mem_results)))
    return {"tenant_id": tenant_id, "memory_seed": mem_results}


def issue_invoice(tenant_id: str, inv: dict) -> None:
    db = get_db()
    if db.invoices.find_one({"tenant_id": tenant_id, "invoice_id": inv["invoice_id"]}):
        return
    doc = {"tenant_id": tenant_id, **inv, "currency": "USD", "outstanding_amount_cents": inv["original_amount_cents"],
           "status": "OPEN", "version": 1, "created_at": utcnow()}
    doc["status"] = sim.invoice_status(doc, ledger.as_of())
    db.invoices.insert_one(doc)
    ledger.post_journal_entry(tenant_id, {
        "journal_entry_id": f"JE-{inv['invoice_id']}-ISSUE", "entry_type": "INVOICE_ISSUED",
        "debit_lines": [{"account": f"{sim.AR}:{inv['invoice_id']}", "amount_cents": inv["original_amount_cents"]}],
        "credit_lines": [{"account": sim.REVENUE, "amount_cents": inv["original_amount_cents"]}],
        "reference_invoice_id": inv["invoice_id"], "idempotency_key": f"{tenant_id}:issue:{inv['invoice_id']}",
        "created_by": "billing",
    })


def publish_remittance(tenant_id: str, content: dict, related: list[str]) -> tuple[dict, bool]:
    env = evidence_svc.issue_synthetic("BANK_REMITTANCE", scenarios.REMITTANCE_SOURCE, content, related)
    return evidence_svc.ingest(tenant_id, env)
