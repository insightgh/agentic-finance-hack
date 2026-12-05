"""Operational agents that share consequential financial state.

- Accounting agent: interprets payments, retrieves customer memory, allocates (records dependencies).
- Collections agent: schedules synthetic reminders for overdue invoices (never sends anything).
- Treasury agent: projects expected receipt timing from invoice balances (projection ≠ actual cash).

Every action records the memories, evidence and entity states that influenced it.
"""
from __future__ import annotations

import re
import uuid
from datetime import timedelta

from app.integrations import providers
from app.integrations.mongodb_adapter import get_db, iso, next_seq, run_transaction, strip_id, utcnow
from app.sim import rewind_sim as sim
from app.services import events
from app.services import evidence as evidence_svc
from app.services import ledger
from app.services.ledger import add_dependency
from app.services.memory_learning import recall_for_agent


def _action_id(agent: str) -> str:
    return f"ACT-{agent[:4]}-{uuid.uuid4().hex[:6]}"


def record_action(tenant_id: str, agent_id: str, action_type: str, *, inputs: list[str], outputs: list[str],
                  memory_ids: list[str], evidence_ids: list[str], explanation: str, status: str = "COMPLETED",
                  extra: dict | None = None, session=None, incident_id: str | None = None) -> dict:
    doc = {"action_id": _action_id(agent_id.split("-")[0]), "tenant_id": tenant_id, "agent_id": agent_id,
           "action_type": action_type, "input_entity_ids": inputs, "memory_ids": memory_ids, "evidence_ids": evidence_ids,
           "output_entity_ids": outputs, "status": status, "explanation": explanation, "incident_id": incident_id,
           "created_at": utcnow(), **(extra or {})}
    get_db().agent_actions.insert_one(dict(doc), session=session)
    return strip_id(doc)


# ----------------------------------------------------------------------------- payments
def receive_payment(tenant_id: str, payment: dict) -> dict:
    """Record payment receipt: Dr Cash / Cr Unapplied Cash (separate from application)."""
    db = get_db()
    if db.payments.find_one({"tenant_id": tenant_id, "payment_id": payment["payment_id"]}):
        return strip_id(db.payments.find_one({"tenant_id": tenant_id, "payment_id": payment["payment_id"]}))

    def txn(session):
        # Re-check inside the transaction: a concurrent receipt of the same payment conflicts and retries here.
        existing = db.payments.find_one({"tenant_id": tenant_id, "payment_id": payment["payment_id"]}, session=session)
        if existing:
            return strip_id(existing)
        memo_ev = evidence_svc.record_memo(tenant_id, payment, session=session)
        doc = {"tenant_id": tenant_id, **payment, "evidence_ids": [memo_ev["evidence_id"]], "version": 1, "created_at": utcnow()}
        db.payments.insert_one(dict(doc), session=session)
        ledger.post_journal_entry(tenant_id, {
            "journal_entry_id": f"JE-{payment['payment_id']}-RECEIPT", "entry_type": "PAYMENT_RECEIPT",
            "debit_lines": [{"account": sim.CASH, "amount_cents": payment["amount_cents"]}],
            "credit_lines": [{"account": f"{sim.UNAPPLIED}:{payment['payment_id']}", "amount_cents": payment["amount_cents"]}],
            "reference_payment_id": payment["payment_id"], "idempotency_key": f"{tenant_id}:receipt:{payment['payment_id']}",
            "created_by": "bank-feed",
        }, session=session)
        ledger.bump_state_version(tenant_id, session=session)
        events.emit(tenant_id, f"Payment {payment['payment_id']} received", agent="system", type="payment_received",
                    detail=f"${payment['amount_cents'] / 100:,.0f} from {payment['customer_id']} · memo \"{payment.get('original_memo', '')}\" · Dr Cash / Cr Unapplied Cash",
                    session=session)
        return strip_id(doc)

    return run_transaction(txn)


def candidate_invoices(tenant_id: str, customer_id: str) -> list[dict]:
    return [strip_id(i) for i in get_db().invoices.find({"tenant_id": tenant_id, "customer_id": customer_id,
                                                          "outstanding_amount_cents": {"$gt": 0}}).sort("issue_date", 1)]


def allocation_query(payment: dict, customer_name: str) -> str:
    return (f"How should payments from {customer_name} with memo '{payment.get('original_memo', '')}' be allocated "
            f"to open enterprise invoices? payment allocation remittance")


def memo_references_invoice(memo: str | None, invoice_id: str | None) -> bool:
    """True only when the memo names the invoice id as a whole token (INV-104 does not match INV-1042)."""
    if not invoice_id or not memo:
        return False
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(invoice_id)}(?![A-Za-z0-9])", memo, re.IGNORECASE) is not None


def payment_allocated_cents(tenant_id: str, payment_id: str, session=None) -> int:
    """Sum of the payment's ACTIVE application allocations (read with the caller's session when given)."""
    return sum(a["amount_cents"] for a in get_db().payment_allocations.find(
        {"tenant_id": tenant_id, "payment_id": payment_id, "status": "ACTIVE",
         "kind": {"$in": ["APPLICATION", None]}}, {"amount_cents": 1}, session=session))


def decide_allocation(tenant_id: str, payment: dict, *, mode: str, session_id: str | None,
                      memories_override: list[dict] | None = None, emit: bool = True) -> dict:
    """Accounting agent reasoning step (no writes).

    mode 'legacy'  — pre-Rewind behaviour: follows retrieved customer memories as rules.
    mode 'guarded' — Rewind behaviour: memory directives steer which tools to use, unverified/superseded
                     memories cannot authorise, and backend guardrails re-check the decision.
    """
    db = get_db()
    cust = db.customers.find_one({"tenant_id": tenant_id, "customer_id": payment["customer_id"]}) or {}
    cands = candidate_invoices(tenant_id, payment["customer_id"])
    if memories_override is not None:
        recall = {"provider": "frozen-pre-incident-snapshot", "mode": "BASELINE", "memories": memories_override, "error": None}
    else:
        recall = recall_for_agent(tenant_id, payment["customer_id"], allocation_query(payment, cust.get("name", "")),
                                  session_id=session_id, agent="accounting")
    mems = recall["memories"]
    # Tool use driven by memory: a usable lesson tells the agent to consult the verified remittance feed.
    wants_lookup = mode == "guarded" and any(
        (m.get("directive") or {}).get("kind") == "REQUIRE_VERIFIED_REMITTANCE" and m.get("can_authorize") for m in mems)
    remittance = evidence_svc.lookup_verified_remittance(tenant_id, payment["payment_id"]) if wants_lookup else None
    if wants_lookup and emit:
        events.emit(tenant_id, "Accounting agent consulted verified remittance feed", agent="accounting", type="tool_call",
                    detail=(f"Learned lesson requires payment-specific evidence for {payment['customer_id']}; "
                            + (f"found {remittance['evidence_id']} → {remittance['content']['invoice_id']}" if remittance
                               else f"no verified remittance for {payment['payment_id']}")))
    ctx = {"tenant_id": tenant_id, "payment": payment, "candidate_invoices": cands, "memories": mems,
           "verified_remittance": remittance, "remittance_lookup_performed": wants_lookup, "mode": mode}
    decision, prov = providers.reason("decide_allocation", ctx)
    guardrail = None
    cand_ids = {c["invoice_id"] for c in cands}
    if decision.decision == "APPLY" and decision.invoice_id not in cand_ids:
        guardrail = f"model chose {decision.invoice_id}, which is not an open candidate invoice"
    elif mode == "guarded" and decision.decision == "APPLY":
        memo_ref = memo_references_invoice(payment.get("original_memo"), decision.invoice_id)
        ev_ok = bool(remittance and remittance.get("verified") and remittance["content"]["invoice_id"] == decision.invoice_id)
        # A unique amount match only backs the decision if it is the invoice the model actually chose.
        unique = [c["invoice_id"] for c in cands if c["outstanding_amount_cents"] == payment["amount_cents"]] == [decision.invoice_id]
        if not (memo_ref or ev_ok or unique):
            guardrail = "APPLY is not backed by an explicit memo reference, verified remittance, or a unique match"
    if guardrail:
        decision.decision = "HOLD_UNAPPLIED"
        decision.invoice_id = None
        decision.request_clarification = True
        decision.rationale = f"[guardrail] {guardrail}. Original rationale: {decision.rationale}"
    used = [m for m in decision.memory_ids_used if any(x["memory_id"] == m for x in mems)]
    return {"decision": decision.decision, "invoice_id": decision.invoice_id,
            "request_clarification": decision.request_clarification, "memory_ids_used": used,
            "ignored_memory_ids": [m for m in decision.ignored_memory_ids if any(x["memory_id"] == m for x in mems)],
            "retrieved_memory_ids": [m["memory_id"] for m in mems],
            "evidence_ids_used": [e for e in decision.evidence_ids_used if remittance and e == remittance["evidence_id"]],
            "rationale": decision.rationale, "guardrail": guardrail, "reasoning": prov, "mode": mode,
            "retrieved_memories": mems, "memory_provider": recall["provider"], "memory_mode": recall["mode"],
            "remittance": remittance, "candidate_invoices": cands}


def commit_allocation_decision(tenant_id: str, payment: dict, d: dict, agent_version: str) -> dict:
    """Persist the accounting agent's decision with full provenance."""
    db = get_db()
    pay_doc = db.payments.find_one({"tenant_id": tenant_id, "payment_id": payment["payment_id"]})
    memo_ev = (pay_doc or {}).get("evidence_ids", [])
    ev_ids = memo_ev + d["evidence_ids_used"]

    def txn(session):
        n = next_seq(f"alloc:{tenant_id}:{payment['payment_id']}", session=session)
        if d["decision"] == "APPLY":
            # Authoritative over-allocation guard, read inside the transaction: concurrent allocations of the
            # same payment both bump the tenant state_version, so the loser conflicts, retries and sees this.
            pay_now = db.payments.find_one({"tenant_id": tenant_id, "payment_id": payment["payment_id"]}, session=session)
            if pay_now is None:
                raise ledger.CommitRejected(f"payment {payment['payment_id']} not found")
            available = pay_now["amount_cents"] - int(pay_now.get("refunded_cents") or 0)
            allocated = payment_allocated_cents(tenant_id, payment["payment_id"], session=session)
            if allocated + payment["amount_cents"] > available:
                raise ledger.CommitRejected(
                    f"payment {payment['payment_id']} already has {allocated} cents allocated of {available}; "
                    f"allocating {payment['amount_cents']} more would over-apply it")
            alloc_id = f"ALLOC-{payment['payment_id']}-{n:02d}"
            je_id = f"JE-{payment['payment_id']}-APP-{n:02d}"
            db.payment_allocations.insert_one({
                "tenant_id": tenant_id, "allocation_id": alloc_id, "payment_id": payment["payment_id"],
                "invoice_id": d["invoice_id"], "amount_cents": payment["amount_cents"], "kind": "APPLICATION",
                "status": "ACTIVE", "reversal_of": None, "reversed_by": None, "incident_id": None,
                "created_by": "accounting-agent", "created_at": utcnow()}, session=session)
            ledger.post_journal_entry(tenant_id, {
                "journal_entry_id": je_id, "entry_type": "PAYMENT_APPLICATION",
                "debit_lines": [{"account": f"{sim.UNAPPLIED}:{payment['payment_id']}", "amount_cents": payment["amount_cents"]}],
                "credit_lines": [{"account": f"{sim.AR}:{d['invoice_id']}", "amount_cents": payment["amount_cents"]}],
                "reference_payment_id": payment["payment_id"], "reference_invoice_id": d["invoice_id"],
                "allocation_id": alloc_id, "idempotency_key": f"{tenant_id}:apply:{alloc_id}", "created_by": "accounting-agent",
            }, session=session)
            inv = db.invoices.find_one({"tenant_id": tenant_id, "invoice_id": d["invoice_id"]}, session=session)
            new_out = inv["outstanding_amount_cents"] - payment["amount_cents"]
            if new_out < 0:
                raise ledger.CommitRejected("allocation would make invoice balance negative")
            db.invoices.update_one({"_id": inv["_id"]}, {"$set": {
                "outstanding_amount_cents": new_out, "status": sim.invoice_status({**inv, "outstanding_amount_cents": new_out}, ledger.as_of())},
                "$inc": {"version": 1}}, session=session)
            outputs = [alloc_id, je_id]
            action_type = "ALLOCATE_PAYMENT"
        else:
            outputs = []
            action_type = "REQUEST_CLARIFICATION" if d.get("request_clarification") else "HOLD_UNAPPLIED"
        act = record_action(tenant_id, "accounting-agent", action_type,
                            inputs=[payment["payment_id"]] + [c["invoice_id"] for c in d["candidate_invoices"]],
                            outputs=outputs, memory_ids=d["memory_ids_used"], evidence_ids=ev_ids,
                            explanation=d["rationale"], session=session,
                            extra={"agent_version": agent_version, "mode": d["mode"], "reasoning": d["reasoning"],
                                   "retrieved_memory_ids": d["retrieved_memory_ids"], "ignored_memory_ids": d["ignored_memory_ids"],
                                   "memory_provider": d["memory_provider"], "memory_mode": d["memory_mode"],
                                   "decision": d["decision"], "invoice_id": d["invoice_id"],
                                   "invoice_states_seen": {c["invoice_id"]: {"outstanding_amount_cents": c["outstanding_amount_cents"],
                                                                             "status": c["status"]} for c in d["candidate_invoices"]}})
        for m in d["memory_ids_used"]:
            add_dependency(tenant_id, m, "memory", act["action_id"], "agent_action", "MEMORY_INFLUENCED_ACTION", session)
        for e in ev_ids:
            add_dependency(tenant_id, e, "evidence", act["action_id"], "agent_action", "EVIDENCE_SUPPORTED_ACTION", session)
        add_dependency(tenant_id, payment["payment_id"], "payment", act["action_id"], "agent_action", "PAYMENT_TRIGGERED_ACTION", session)
        if d["decision"] == "APPLY":
            add_dependency(tenant_id, act["action_id"], "agent_action", outputs[0], "allocation", "ACTION_CREATED_ALLOCATION", session)
            add_dependency(tenant_id, outputs[0], "allocation", outputs[1], "journal_entry", "ALLOCATION_POSTED_ENTRY", session)
            add_dependency(tenant_id, outputs[0], "allocation", d["invoice_id"], "invoice", "ALLOCATION_AFFECTED_INVOICE", session)
            # The decision also implicitly asserted that the other candidate invoices remain unpaid.
            for c in d["candidate_invoices"]:
                if c["invoice_id"] != d["invoice_id"]:
                    add_dependency(tenant_id, act["action_id"], "agent_action", c["invoice_id"], "invoice",
                                   "DECISION_LEFT_INVOICE_OPEN", session)
        ledger.bump_state_version(tenant_id, session=session)
        if d["decision"] == "APPLY":
            title = f"Accounting agent allocated {payment['payment_id']} to {d['invoice_id']}"
        else:
            title = f"Accounting agent held {payment['payment_id']} as unapplied cash"
        events.emit(tenant_id, title, agent="accounting", type="allocation_decision",
                    level="info" if d["decision"] == "APPLY" else "warning",
                    detail=f"{d['rationale']} · memories used: {', '.join(d['memory_ids_used']) or 'none'} · reasoning: {d['reasoning']['provider']} ({d['reasoning']['mode']})",
                    data={"action_id": act["action_id"], "mode": d["mode"]}, session=session)
        return act

    return run_transaction(txn)


# ----------------------------------------------------------------------------- collections
def run_collections_agent(tenant_id: str) -> list[dict]:
    db = get_db()
    created = []

    def txn(session):
        out = []
        for inv in db.invoices.find({"tenant_id": tenant_id, "outstanding_amount_cents": {"$gt": 0}}, session=session).sort("invoice_id", 1):
            if sim.invoice_status(inv, ledger.as_of()) != "OVERDUE":
                continue
            if db.collection_actions.find_one({"tenant_id": tenant_id, "invoice_id": inv["invoice_id"], "status": "PENDING"}, session=session):
                continue
            n = next_seq(f"col:{tenant_id}:{inv['invoice_id']}", session=session)
            col_id = f"COL-{inv['invoice_id']}-{n:02d}"
            days = (sim._date(ledger.as_of()) - sim._date(inv["due_date"])).days
            sched = (utcnow() + timedelta(hours=18)).replace(minute=0, second=0, microsecond=0)
            col = {"tenant_id": tenant_id, "collection_action_id": col_id, "invoice_id": inv["invoice_id"],
                   "customer_id": inv["customer_id"], "action_type": "PAYMENT_REMINDER", "status": "PENDING",
                   "channel": "email (synthetic outbound queue — never sent)", "scheduled_for": iso(sched),
                   "amount_cents": inv["outstanding_amount_cents"], "created_by": "collections-agent",
                   "canceled_by_incident": None, "created_at": utcnow(),
                   "message_preview": f"Reminder: {inv['invoice_id']} for ${inv['outstanding_amount_cents'] / 100:,.0f} is {days} days past due. (synthetic — never sent)"}
            db.collection_actions.insert_one(dict(col), session=session)
            act = record_action(tenant_id, "collections-agent", "SCHEDULE_REMINDER", inputs=[inv["invoice_id"]],
                                outputs=[col_id], memory_ids=[], evidence_ids=[],
                                explanation=f"{inv['invoice_id']} shows ${inv['outstanding_amount_cents'] / 100:,.0f} outstanding, {days} days overdue",
                                session=session, extra={"invoice_state_seen": {"invoice_id": inv["invoice_id"],
                                                                               "outstanding_amount_cents": inv["outstanding_amount_cents"],
                                                                               "status": "OVERDUE", "version": inv.get("version")}})
            add_dependency(tenant_id, inv["invoice_id"], "invoice", act["action_id"], "agent_action", "INVOICE_TRIGGERED_COLLECTION", session)
            add_dependency(tenant_id, act["action_id"], "agent_action", col_id, "collection_action", "ACTION_CREATED_REMINDER", session)
            events.emit(tenant_id, f"Collections agent queued reminder for {inv['invoice_id']}", agent="collections",
                        type="reminder_scheduled", level="warning",
                        detail=f"{col_id} scheduled {iso(sched)} · believes {inv['invoice_id']} is unpaid and {days} days overdue · synthetic, never sent",
                        session=session)
            out.append(strip_id(col))
        if out:
            ledger.bump_state_version(tenant_id, session=session)
        return out

    created = run_transaction(txn)
    return created


# ----------------------------------------------------------------------------- treasury
def run_treasury_agent(tenant_id: str, note: str = "") -> dict:
    db = get_db()
    from app.services import market_context

    holidays = market_context.pinned_for_snapshot(ledger.as_of()).get("fed_holidays")

    def txn(session):
        invoices = list(db.invoices.find({"tenant_id": tenant_id}, session=session))
        fc = sim.compute_forecast([{k: i[k] for k in ("invoice_id", "outstanding_amount_cents", "due_date")} for i in invoices],
                                  ledger.as_of(), holidays)
        cur = ledger.current_forecast(tenant_id, session=session)
        if cur and cur["forecast_id"] == fc["forecast_id"]:
            return strip_id(cur)
        doc = ledger.write_forecast(tenant_id, fc, "treasury-agent", session=session, basis_note=note)
        open_ids = [i["invoice_id"] for i in invoices if i["outstanding_amount_cents"] > 0]
        act = record_action(tenant_id, "treasury-agent", "UPDATE_CASH_FORECAST", inputs=[i["invoice_id"] for i in invoices],
                            outputs=[doc["forecast_id"]], memory_ids=[], evidence_ids=[],
                            explanation=(f"Projected ${fc['total_expected_cents'] / 100:,.0f} expected receipts "
                                         f"(weighted ${fc['weighted_expected_cents'] / 100:,.0f}) from open invoices {', '.join(open_ids) or 'none'}"),
                            session=session, extra={"invoice_states_seen": {i["invoice_id"]: i["outstanding_amount_cents"] for i in invoices}})
        for i in invoices:
            add_dependency(tenant_id, i["invoice_id"], "invoice", act["action_id"], "agent_action", "INVOICE_INFLUENCED_FORECAST", session)
        add_dependency(tenant_id, act["action_id"], "agent_action", doc["forecast_id"], "forecast", "ACTION_CREATED_FORECAST", session)
        ledger.bump_state_version(tenant_id, session=session)
        lines = "; ".join(f"{l['invoice_id']} {l['basis']} {l['expected_date']} @ {l['confidence_bps'] / 100:.0f}%" for l in fc["lines"])
        events.emit(tenant_id, f"Treasury agent updated cash forecast v{doc['version']}", agent="treasury", type="forecast_updated",
                    detail=f"Expected inflows (projection, not cash): {lines or 'none'}", session=session)
        return strip_id(doc)

    return run_transaction(txn)
