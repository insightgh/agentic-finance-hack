#!/usr/bin/env python3
"""Rewind deterministic financial simulator.

Dependency-free (Python standard library only) so the exact same file can be copied
into an isolated sandbox branch (Archil, or the local subprocess provider) and run as:

    python3 rewind_sim.py snapshot.json plan.json > result.json

It applies a candidate recovery plan, built only from a fixed allowlist of financial
operations, to a copy of a canonical financial snapshot, then evaluates deterministic
accounting invariants on the result.  It never touches a database, network or
credentials.  The trusted backend imports this same module to independently
re-execute every plan before it is allowed to commit, so a sandbox's claim that a plan
"passed" is never trusted on its own.

All monetary values are integer cents.  Floating point is never used for money.
"""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import sys
import time

SIM_VERSION = "rewind-sim/1.0.0"
SNAPSHOT_SCHEMA = "rewind.snapshot/v1"

# ---------------------------------------------------------------------------
# Chart of accounts
# ---------------------------------------------------------------------------
CASH = "CASH"
UNAPPLIED = "UNAPPLIED_CASH"
AR = "ACCOUNTS_RECEIVABLE"
REVENUE = "REVENUE"
DEBIT_NORMAL = {CASH, AR}
CREDIT_NORMAL = {UNAPPLIED, REVENUE}

ALLOWED_OPS = (
    "REVERSE_ALLOCATION",
    "APPLY_PAYMENT",
    "CANCEL_PENDING_REMINDER",
    "RECALCULATE_FORECAST",
    "REQUEST_CLARIFICATION",
    "REQUEST_APPROVAL",
    "PROPOSE_REFUND",
)

# Deterministic operational cost model (integer cents). Documented in README.
COST_MODEL = {
    "REVERSE_ALLOCATION": ("Compensating journal adjustment", 500),
    "APPLY_PAYMENT": ("Cash application entry", 500),
    "CANCEL_PENDING_REMINDER": ("Cancel queued reminder", 100),
    "RECALCULATE_FORECAST": ("Forecast recalculation", 0),
    "REQUEST_CLARIFICATION": ("Analyst clarification request", 2500),
    "REQUEST_APPROVAL": ("Human approval review", 5000),
}
REFUND_WIRE_FEE_CENTS = 4500
REFUND_RECOLLECTION_EFFORT_CENTS = 15000
# Cost of capital while refunded cash is re-collected: 5% APR for 30 days, basis points math.
REFUND_FLOAT_APR_BPS = 500
REFUND_FLOAT_DAYS = 30

OVERDUE_EXPECTED_DELAY_DAYS = 21
OVERDUE_CONFIDENCE_BPS = 7000
CURRENT_CONFIDENCE_BPS = 9500


# ---------------------------------------------------------------------------
# Canonical serialisation + hashing
# ---------------------------------------------------------------------------
def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(obj) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def plan_hash(tenant_id: str, incident_id: str, base_snapshot_hash: str, operations: list) -> str:
    return sha256_hex(
        {
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "base_snapshot_hash": base_snapshot_hash,
            "operations": operations,
        }
    )


def snapshot_hash(snapshot: dict) -> str:
    return sha256_hex(snapshot)


def state_hash(state: dict) -> str:
    """Hash of the financial state that results from a plan (excludes plan bookkeeping)."""
    keys = ("tenant_id", "currency", "invoices", "payments", "allocations", "journal_entries",
            "collection_actions", "forecast")
    return sha256_hex({k: state.get(k) for k in keys})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _date(s: str) -> _dt.date:
    return _dt.date.fromisoformat(s[:10])


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _root(account: str) -> str:
    return account.split(":", 1)[0]


def _sub(account: str):
    parts = account.split(":", 1)
    return parts[1] if len(parts) == 2 else None


def _by_id(items, key):
    return {it[key]: it for it in items}


def invoice_status(inv: dict, as_of: str) -> str:
    out = inv["outstanding_amount_cents"]
    if out == 0:
        return "PAID"
    if out < 0:
        return "OVERPAID"
    # A past-due balance is OVERDUE even when partially paid, so collections still chases it.
    if _date(inv["due_date"]) < _date(as_of):
        return "OVERDUE"
    if out < inv["original_amount_cents"]:
        return "PARTIALLY_PAID"
    return "OPEN"


def account_balances(journal_entries: list) -> dict:
    """Signed natural balances keyed by full account (e.g. 'AR:INV-1')."""
    bal: dict = {}
    for je in journal_entries:
        for line in je.get("debit_lines", []):
            a = line["account"]
            sign = 1 if _root(a) in DEBIT_NORMAL else -1
            bal[a] = bal.get(a, 0) + sign * line["amount_cents"]
        for line in je.get("credit_lines", []):
            a = line["account"]
            sign = -1 if _root(a) in DEBIT_NORMAL else 1
            bal[a] = bal.get(a, 0) + sign * line["amount_cents"]
    return bal


def root_balance(balances: dict, root: str) -> int:
    return sum(v for k, v in balances.items() if _root(k) == root)


def active_allocated(state: dict, payment_id: str) -> int:
    return sum(
        a["amount_cents"]
        for a in state["allocations"]
        if a["payment_id"] == payment_id and a.get("kind", "APPLICATION") == "APPLICATION" and a["status"] == "ACTIVE"
    )


def next_business_day(d: _dt.date, holidays: set) -> _dt.date:
    while d.weekday() >= 5 or d.isoformat() in holidays:
        d += _dt.timedelta(days=1)
    return d


def compute_forecast(invoices: list, as_of: str, holidays: list | None = None) -> dict:
    """Deterministic expected-receipt forecast from open invoice balances.

    Projected cash is an expectation, never actual cash.  Current invoices are expected on
    their due date at 95% confidence; overdue invoices are pushed out 21 days at 70%.
    When a pinned bank-holiday calendar is supplied (snapshot.context.market.fed_holidays),
    expected settlement dates that fall on a weekend or Federal Reserve holiday roll to the
    next business day.
    """
    as_of_d = _date(as_of)
    hol = set(holidays) if holidays is not None else None
    lines = []
    for inv in sorted(invoices, key=lambda i: i["invoice_id"]):
        out = inv["outstanding_amount_cents"]
        if out <= 0:
            continue
        due = _date(inv["due_date"])
        if due >= as_of_d:
            expected, conf, basis = due, CURRENT_CONFIDENCE_BPS, "DUE_DATE"
        else:
            expected, conf, basis = as_of_d + _dt.timedelta(days=OVERDUE_EXPECTED_DELAY_DAYS), OVERDUE_CONFIDENCE_BPS, "OVERDUE_RISK"
        line = {
            "invoice_id": inv["invoice_id"],
            "expected_date": expected.isoformat(),
            "amount_cents": out,
            "confidence_bps": conf,
            "weighted_cents": out * conf // 10000,
            "basis": basis,
        }
        if hol is not None:
            settle = next_business_day(expected, hol)
            if settle != expected:
                line["expected_date"] = settle.isoformat()
                line["rolled_from"] = expected.isoformat()
        lines.append(line)
    buckets = []
    for label, lo, hi in (("0-30 days", 0, 30), ("31-60 days", 31, 60), ("61+ days", 61, 100000)):
        amt = sum(l["amount_cents"] for l in lines if lo <= (_date(l["expected_date"]) - as_of_d).days <= hi)
        w = sum(l["weighted_cents"] for l in lines if lo <= (_date(l["expected_date"]) - as_of_d).days <= hi)
        buckets.append({"label": label, "amount_cents": amt, "weighted_cents": w})
    body = {
        "as_of": as_of,
        "lines": lines,
        "total_expected_cents": sum(l["amount_cents"] for l in lines),
        "weighted_expected_cents": sum(l["weighted_cents"] for l in lines),
        "buckets": buckets,
    }
    if hol is not None:
        body["calendar"] = "business-days (pinned Federal Reserve holidays)"
    body["forecast_id"] = "FC-" + sha256_hex(body)[:10]
    return body


def _forecast_core(fc):
    if not fc:
        return None
    return {k: fc.get(k) for k in ("as_of", "lines", "total_expected_cents", "weighted_expected_cents")}


# ---------------------------------------------------------------------------
# Plan execution
# ---------------------------------------------------------------------------
class _Ctx:
    def __init__(self, snapshot: dict, plan: dict):
        self.state = copy.deepcopy({k: snapshot[k] for k in (
            "tenant_id", "currency", "as_of", "invoices", "payments", "allocations",
            "journal_entries", "collection_actions", "forecast")})
        self.tenant_id = snapshot["tenant_id"]
        self.incident_id = plan.get("incident_id") or snapshot.get("context", {}).get("incident_id") or "INC"
        self.plan_hash = plan["plan_hash"]
        self.short = self.plan_hash[:8]
        self.executed = []
        self.op_errors = []
        self.new_journal_entries = []
        self.new_allocations = []
        self.allocation_updates = []
        self.collection_updates = []
        self.requests = []
        self.external_cash_movement_cents = 0
        self.approval_requirements = []
        self.market = (snapshot.get("context") or {}).get("market") or {}
        self.holidays = self.market.get("fed_holidays") if self.market else None

    def new_id(self, prefix: str, idx: int, suffix: str = "") -> str:
        return f"{prefix}-{self.short}-{idx:02d}{suffix}"


def _fail(ctx, idx, op, msg):
    ctx.op_errors.append({"index": idx, "type": op.get("type"), "error": msg})
    ctx.executed.append({"index": idx, "type": op.get("type"), "status": "REJECTED", "detail": msg})


def _post_je(ctx, idx, entry_type, debit, credit, payment_id=None, invoice_id=None, compensates=None, allocation_id=None, suffix=""):
    je = {
        "journal_entry_id": ctx.new_id("JE", idx, suffix),
        "entry_type": entry_type,
        "currency": ctx.state["currency"],
        "debit_lines": debit,
        "credit_lines": credit,
        "reference_payment_id": payment_id,
        "reference_invoice_id": invoice_id,
        "compensates_entry_id": compensates,
        "allocation_id": allocation_id,
        "incident_id": ctx.incident_id,
        "idempotency_key": f"{ctx.tenant_id}:{ctx.incident_id}:{ctx.plan_hash}:{idx}{suffix}",
    }
    ctx.state["journal_entries"].append(je)
    ctx.new_journal_entries.append(je)
    return je


def _op_reverse_allocation(ctx, idx, op):
    allocs = _by_id(ctx.state["allocations"], "allocation_id")
    alloc = allocs.get(op.get("allocation_id"))
    if alloc is None:
        return _fail(ctx, idx, op, f"allocation {op.get('allocation_id')} not found in snapshot")
    if alloc.get("kind", "APPLICATION") != "APPLICATION" or alloc["status"] != "ACTIVE":
        return _fail(ctx, idx, op, f"allocation {alloc['allocation_id']} is not an active application (status={alloc['status']})")
    inv = _by_id(ctx.state["invoices"], "invoice_id").get(alloc["invoice_id"])
    if inv is None:
        return _fail(ctx, idx, op, f"invoice {alloc['invoice_id']} not found")
    amt = alloc["amount_cents"]
    original_je = next(
        (j for j in ctx.state["journal_entries"]
         if j.get("allocation_id") == alloc["allocation_id"] and j["entry_type"] == "PAYMENT_APPLICATION"),
        None,
    )
    rev_id = ctx.new_id("ALLOC", idx, "R")
    je = _post_je(
        ctx, idx, "APPLICATION_REVERSAL",
        debit=[{"account": f"{AR}:{inv['invoice_id']}", "amount_cents": amt}],
        credit=[{"account": f"{UNAPPLIED}:{alloc['payment_id']}", "amount_cents": amt}],
        payment_id=alloc["payment_id"], invoice_id=inv["invoice_id"],
        compensates=original_je["journal_entry_id"] if original_je else None,
        allocation_id=rev_id,
    )
    reversal = {
        "allocation_id": rev_id,
        "payment_id": alloc["payment_id"],
        "invoice_id": alloc["invoice_id"],
        "amount_cents": amt,
        "kind": "REVERSAL",
        "status": "POSTED",
        "reversal_of": alloc["allocation_id"],
        "reversed_by": None,
        "incident_id": ctx.incident_id,
    }
    ctx.state["allocations"].append(reversal)
    ctx.new_allocations.append(reversal)
    alloc["status"] = "REVERSED"
    alloc["reversed_by"] = rev_id
    ctx.allocation_updates.append({"allocation_id": alloc["allocation_id"], "status": "REVERSED", "reversed_by": rev_id})
    before = inv["outstanding_amount_cents"]
    inv["outstanding_amount_cents"] = before + amt
    ctx.executed.append({
        "index": idx, "type": "REVERSE_ALLOCATION", "status": "EXECUTED",
        "detail": f"Reversed {alloc['allocation_id']} ({amt} cents) from {inv['invoice_id']} via compensating entry {je['journal_entry_id']}",
    })


def _op_apply_payment(ctx, idx, op):
    pays = _by_id(ctx.state["payments"], "payment_id")
    invs = _by_id(ctx.state["invoices"], "invoice_id")
    pay = pays.get(op.get("payment_id"))
    inv = invs.get(op.get("invoice_id"))
    amt = op.get("amount_cents")
    if pay is None:
        return _fail(ctx, idx, op, f"payment {op.get('payment_id')} not found")
    if inv is None:
        return _fail(ctx, idx, op, f"invoice {op.get('invoice_id')} not found")
    if not _is_int(amt) or amt <= 0:
        return _fail(ctx, idx, op, "amount_cents must be a positive integer")
    if pay["customer_id"] != inv["customer_id"] or pay["currency"] != inv["currency"]:
        return _fail(ctx, idx, op, "payment and invoice customer/currency mismatch")
    # Permissive execution: over-application is executed so the resulting broken state
    # is visible, and the invariant checker (not this function) rejects the plan.
    alloc_id = ctx.new_id("ALLOC", idx)
    je = _post_je(
        ctx, idx, "PAYMENT_APPLICATION",
        debit=[{"account": f"{UNAPPLIED}:{pay['payment_id']}", "amount_cents": amt}],
        credit=[{"account": f"{AR}:{inv['invoice_id']}", "amount_cents": amt}],
        payment_id=pay["payment_id"], invoice_id=inv["invoice_id"], allocation_id=alloc_id,
    )
    alloc = {
        "allocation_id": alloc_id,
        "payment_id": pay["payment_id"],
        "invoice_id": inv["invoice_id"],
        "amount_cents": amt,
        "kind": "APPLICATION",
        "status": "ACTIVE",
        "reversal_of": None,
        "reversed_by": None,
        "incident_id": ctx.incident_id,
    }
    ctx.state["allocations"].append(alloc)
    ctx.new_allocations.append(alloc)
    inv["outstanding_amount_cents"] -= amt
    ctx.executed.append({
        "index": idx, "type": "APPLY_PAYMENT", "status": "EXECUTED",
        "detail": f"Applied {amt} cents of {pay['payment_id']} to {inv['invoice_id']} ({je['journal_entry_id']})",
    })


def _op_cancel_reminder(ctx, idx, op):
    cols = _by_id(ctx.state["collection_actions"], "collection_action_id")
    col = cols.get(op.get("collection_action_id"))
    if col is None:
        return _fail(ctx, idx, op, f"collection action {op.get('collection_action_id')} not found")
    if col["status"] == "SENT":
        return _fail(ctx, idx, op, f"{col['collection_action_id']} was already sent; history is preserved and a corrective follow-up must be proposed instead")
    if col["status"] != "PENDING":
        return _fail(ctx, idx, op, f"{col['collection_action_id']} is not pending (status={col['status']})")
    col["status"] = "CANCELED"
    col["canceled_by_incident"] = ctx.incident_id
    ctx.collection_updates.append({"collection_action_id": col["collection_action_id"], "status": "CANCELED"})
    ctx.executed.append({
        "index": idx, "type": "CANCEL_PENDING_REMINDER", "status": "EXECUTED",
        "detail": f"Canceled pending reminder {col['collection_action_id']} for {col['invoice_id']}",
    })


def _op_recalc_forecast(ctx, idx, op):
    ctx.state["forecast"] = compute_forecast(ctx.state["invoices"], ctx.state["as_of"], ctx.holidays)
    ctx.executed.append({
        "index": idx, "type": "RECALCULATE_FORECAST", "status": "EXECUTED",
        "detail": f"Recalculated expected receipts from corrected invoice balances ({ctx.state['forecast']['forecast_id']})",
    })


def _op_request_clarification(ctx, idx, op):
    ctx.requests.append({"type": "CLARIFICATION", "payment_id": op.get("payment_id"), "reason": op.get("reason", "")})
    ctx.approval_requirements.append("CLARIFICATION_REQUESTED")
    ctx.executed.append({"index": idx, "type": "REQUEST_CLARIFICATION", "status": "EXECUTED",
                         "detail": f"Clarification request recorded: {op.get('reason', '')}"})


def _op_request_approval(ctx, idx, op):
    ctx.requests.append({"type": "APPROVAL", "reason": op.get("reason", "")})
    ctx.approval_requirements.append("EXPLICIT_APPROVAL_REQUESTED")
    ctx.executed.append({"index": idx, "type": "REQUEST_APPROVAL", "status": "EXECUTED",
                         "detail": f"Approval request recorded: {op.get('reason', '')}"})


def _op_propose_refund(ctx, idx, op):
    pays = _by_id(ctx.state["payments"], "payment_id")
    pay = pays.get(op.get("payment_id"))
    amt = op.get("amount_cents")
    if pay is None:
        return _fail(ctx, idx, op, f"payment {op.get('payment_id')} not found")
    if not _is_int(amt) or amt <= 0:
        return _fail(ctx, idx, op, "amount_cents must be a positive integer")
    je = _post_je(
        ctx, idx, "REFUND",
        debit=[{"account": f"{UNAPPLIED}:{pay['payment_id']}", "amount_cents": amt}],
        credit=[{"account": CASH, "amount_cents": amt}],
        payment_id=pay["payment_id"],
    )
    pay["refunded_cents"] = pay.get("refunded_cents", 0) + amt
    ctx.external_cash_movement_cents += amt
    ctx.approval_requirements.append("REFUND")
    ctx.executed.append({
        "index": idx, "type": "PROPOSE_REFUND", "status": "EXECUTED",
        "detail": f"Simulated outbound refund of {amt} cents for {pay['payment_id']} ({je['journal_entry_id']}); real refund requires human approval",
    })


_DISPATCH = {
    "REVERSE_ALLOCATION": _op_reverse_allocation,
    "APPLY_PAYMENT": _op_apply_payment,
    "CANCEL_PENDING_REMINDER": _op_cancel_reminder,
    "RECALCULATE_FORECAST": _op_recalc_forecast,
    "REQUEST_CLARIFICATION": _op_request_clarification,
    "REQUEST_APPROVAL": _op_request_approval,
    "PROPOSE_REFUND": _op_propose_refund,
}


def _refresh_statuses(state):
    for inv in state["invoices"]:
        inv["status"] = invoice_status(inv, state["as_of"])


# ---------------------------------------------------------------------------
# Invariants
# ---------------------------------------------------------------------------
def _check(code, description, passed, severity="HARD", detail=""):
    return {"code": code, "description": description, "passed": bool(passed), "severity": severity, "detail": detail}


def check_invariants(base: dict, state: dict, plan_ops: list, context: dict, external_cash_movement_cents: int = 0) -> list:
    results = []
    tenant_id = base["tenant_id"]
    invs = _by_id(state["invoices"], "invoice_id")
    pays = _by_id(state["payments"], "payment_id")
    has_cash_op = any(op.get("type") == "PROPOSE_REFUND" for op in plan_ops)

    # 1. journal entries balance and are positive integer cents
    bad = []
    non_int = []
    for je in state["journal_entries"]:
        lines = je.get("debit_lines", []) + je.get("credit_lines", [])
        if any((not _is_int(l["amount_cents"])) or l["amount_cents"] <= 0 for l in lines):
            non_int.append(je["journal_entry_id"])
        d = sum(l["amount_cents"] for l in je.get("debit_lines", []) if _is_int(l["amount_cents"]))
        c = sum(l["amount_cents"] for l in je.get("credit_lines", []) if _is_int(l["amount_cents"]))
        if d != c or d == 0:
            bad.append(je["journal_entry_id"])
    results.append(_check("JOURNAL_BALANCED", "Every journal entry balances (debits = credits)", not bad,
                          detail="all entries balance" if not bad else f"unbalanced: {', '.join(bad)}"))
    all_amounts = [inv["original_amount_cents"] for inv in state["invoices"]] + \
                  [inv["outstanding_amount_cents"] for inv in state["invoices"]] + \
                  [p["amount_cents"] for p in state["payments"]] + \
                  [a["amount_cents"] for a in state["allocations"]]
    results.append(_check("INTEGER_CENTS", "All monetary amounts are positive integer cents on journal lines",
                          not non_int and all(_is_int(v) for v in all_amounts),
                          detail="ok" if not non_int else f"invalid lines in {', '.join(non_int)}"))

    balances = account_balances(state["journal_entries"])

    # 2. payment not over-allocated / not allocated twice
    over = []
    for p in state["payments"]:
        alloc = active_allocated(state, p["payment_id"])
        limit = p["amount_cents"] - p.get("refunded_cents", 0)
        if alloc > limit:
            over.append(f"{p['payment_id']} allocated {alloc} > available {limit}")
    results.append(_check("PAYMENT_NOT_OVERALLOCATED", "A payment is never allocated more than once / beyond its amount",
                          not over, detail="ok" if not over else "; ".join(over)))

    # 3. unapplied cash non-negative per payment (ledger view)
    neg_un = [f"{k} = {v}" for k, v in balances.items() if _root(k) == UNAPPLIED and v < 0]
    results.append(_check("UNAPPLIED_CASH_NON_NEGATIVE", "Unapplied cash per payment never goes negative",
                          not neg_un, detail="ok" if not neg_un else "; ".join(neg_un)))

    # 4. invoice balances non-negative
    neg_inv = [f"{i['invoice_id']} = {i['outstanding_amount_cents']}" for i in state["invoices"] if i["outstanding_amount_cents"] < 0]
    results.append(_check("INVOICE_BALANCE_NON_NEGATIVE", "Invoice outstanding balances cannot become negative",
                          not neg_inv, detail="ok" if not neg_inv else "; ".join(neg_inv)))

    # 5. sub-ledger reconciles to journal and allocations
    recon = []
    for inv in state["invoices"]:
        applied = sum(a["amount_cents"] for a in state["allocations"]
                      if a["invoice_id"] == inv["invoice_id"] and a.get("kind", "APPLICATION") == "APPLICATION" and a["status"] == "ACTIVE")
        if inv["original_amount_cents"] - applied != inv["outstanding_amount_cents"]:
            recon.append(f"{inv['invoice_id']}: original-applied={inv['original_amount_cents'] - applied} != outstanding {inv['outstanding_amount_cents']}")
        ar = balances.get(f"{AR}:{inv['invoice_id']}", 0)
        if ar != inv["outstanding_amount_cents"]:
            recon.append(f"{inv['invoice_id']}: AR ledger {ar} != outstanding {inv['outstanding_amount_cents']}")
    for p in state["payments"]:
        un = balances.get(f"{UNAPPLIED}:{p['payment_id']}", 0)
        expected = p["amount_cents"] - p.get("refunded_cents", 0) - active_allocated(state, p["payment_id"])
        if un != expected:
            recon.append(f"{p['payment_id']}: unapplied ledger {un} != expected {expected}")
    results.append(_check("SUBLEDGER_RECONCILES", "Invoice, payment and allocation sub-ledgers reconcile to the journal",
                          not recon, detail="ok" if not recon else "; ".join(recon)))

    # 6. entity consistency (tenant, customer, currency)
    mism = []
    for a in state["allocations"]:
        p, i = pays.get(a["payment_id"]), invs.get(a["invoice_id"])
        if p is None or i is None:
            mism.append(f"{a['allocation_id']} references unknown entity")
            continue
        if p["customer_id"] != i["customer_id"]:
            mism.append(f"{a['allocation_id']} customer mismatch")
        if p["currency"] != i["currency"] or p["currency"] != state["currency"]:
            mism.append(f"{a['allocation_id']} currency mismatch")
    for coll in ("invoices", "payments"):
        for e in state[coll]:
            if e.get("tenant_id", tenant_id) != tenant_id:
                mism.append(f"{coll} entity from another tenant")
    for je in state["journal_entries"]:
        if je.get("currency", state["currency"]) != state["currency"]:
            mism.append(f"{je['journal_entry_id']} currency mismatch")
    results.append(_check("ENTITY_CONSISTENCY", "Payment, invoice, customer, tenant and currency match",
                          not mism, detail="ok" if not mism else "; ".join(mism)))

    # 7. history preserved: base journal entries identical, base allocations only ACTIVE->REVERSED
    hist = []
    cur_je = _by_id(state["journal_entries"], "journal_entry_id")
    for je in base["journal_entries"]:
        if je["journal_entry_id"] not in cur_je:
            hist.append(f"{je['journal_entry_id']} deleted")
        elif sha256_hex(cur_je[je["journal_entry_id"]]) != sha256_hex(je):
            hist.append(f"{je['journal_entry_id']} modified")
    cur_alloc = _by_id(state["allocations"], "allocation_id")
    for a in base["allocations"]:
        c = cur_alloc.get(a["allocation_id"])
        if c is None:
            hist.append(f"{a['allocation_id']} deleted")
            continue
        immutable = ("payment_id", "invoice_id", "amount_cents", "kind", "reversal_of")
        if any(c.get(k) != a.get(k) for k in immutable):
            hist.append(f"{a['allocation_id']} immutable field changed")
        if c["status"] != a["status"] and not (a["status"] == "ACTIVE" and c["status"] == "REVERSED" and c.get("reversed_by")):
            hist.append(f"{a['allocation_id']} illegal status transition {a['status']}->{c['status']}")
    cur_col = _by_id(state["collection_actions"], "collection_action_id")
    for col in base["collection_actions"]:
        if col["collection_action_id"] not in cur_col:
            hist.append(f"{col['collection_action_id']} deleted")
        elif col["status"] == "SENT" and cur_col[col["collection_action_id"]]["status"] != "SENT":
            hist.append(f"{col['collection_action_id']} sent message rewritten")
    results.append(_check("HISTORY_PRESERVED", "Original journal entries, allocations and sent messages are preserved (append-only)",
                          not hist, detail="ok" if not hist else "; ".join(hist)))

    # 8. actual cash unchanged unless the plan explicitly proposes a cash movement
    base_bal = account_balances(base["journal_entries"])
    cash_before, cash_after = root_balance(base_bal, CASH), root_balance(balances, CASH)
    if has_cash_op:
        results.append(_check("CASH_UNCHANGED_FOR_REALLOCATION", "Actual cash does not change during a non-cash reallocation",
                              True, severity="INFO",
                              detail=f"plan declares an external cash movement ({cash_before} -> {cash_after}); evaluated under refund controls"))
    else:
        results.append(_check("CASH_UNCHANGED_FOR_REALLOCATION", "Actual cash does not change during a non-cash reallocation",
                              cash_before == cash_after, detail=f"cash {cash_before} -> {cash_after}"))

    # 9. no unauthorized refunds or transfers (requires approval; never auto-executable)
    results.append(_check("NO_UNAUTHORIZED_CASH_MOVEMENT", "No refund or transfer executes without explicit human approval",
                          external_cash_movement_cents == 0, severity="APPROVAL",
                          detail="no external cash movement" if external_cash_movement_cents == 0
                          else f"external cash movement of {external_cash_movement_cents} cents requires human approval"))

    pid, vinv = context.get("payment_id"), context.get("verified_invoice_id")
    base_allocs = _by_id(base["allocations"], "allocation_id")
    # Invoices this incident is about: the verified invoice plus every invoice the payment was applied to in the base state.
    incident_invoices = set()
    if pid and vinv:
        incident_invoices = {vinv} | {a["invoice_id"] for a in base["allocations"]
                                      if a["payment_id"] == pid and a.get("kind", "APPLICATION") == "APPLICATION"}

    # 10. dependent pending collections corrected -- only violations the plan introduces (not stale in the base
    # state) or ones on the incident's own invoices; pre-existing unrelated stale reminders are not this plan's job.
    binvs = _by_id(base["invoices"], "invoice_id")

    def _stale(col, inv_index):
        return col["status"] == "PENDING" and inv_index.get(col["invoice_id"], {}).get("outstanding_amount_cents", 1) <= 0

    base_stale = {c["collection_action_id"] for c in base["collection_actions"] if _stale(c, binvs)}
    stale_cols = [c["collection_action_id"] for c in state["collection_actions"]
                  if _stale(c, invs) and (c["collection_action_id"] not in base_stale or c["invoice_id"] in incident_invoices)]
    preexisting = sorted(c["collection_action_id"] for c in state["collection_actions"]
                         if _stale(c, invs) and c["collection_action_id"] not in stale_cols)
    results.append(_check("DEPENDENT_COLLECTIONS_CORRECTED", "No pending collection reminder targets a paid invoice",
                          not stale_cols,
                          detail=("ok" if not stale_cols else f"pending reminders on paid invoices: {', '.join(stale_cols)}")
                          + (f" (pre-existing, outside this incident: {', '.join(preexisting)})" if preexisting else "")))

    # 11. forecast consistent with invoice state
    market = context.get("market") or {}
    expected_fc = compute_forecast(state["invoices"], state["as_of"], market.get("fed_holidays") if market else None)
    fc_ok = _forecast_core(state.get("forecast")) == _forecast_core(expected_fc)
    results.append(_check("FORECAST_CONSISTENT", "Cash forecast is recalculated consistently from invoice balances",
                          fc_ok, detail="ok" if fc_ok else "forecast still reflects pre-correction invoice state"))

    # 12. contradiction resolved: payment no longer actively applied against verified evidence
    if pid and vinv:
        wrong = [a["allocation_id"] for a in state["allocations"]
                 if a["payment_id"] == pid and a.get("kind", "APPLICATION") == "APPLICATION"
                 and a["status"] == "ACTIVE" and a["invoice_id"] != vinv]
        results.append(_check("CONTRADICTION_RESOLVED", "No active allocation contradicts verified remittance evidence",
                              not wrong, detail="ok" if not wrong else f"still active against evidence: {', '.join(wrong)}"))

        # 13. the verified invoice actually receives the verified amount (or, on the refund path, the freed
        # cash is fully accounted for by the proposed refund).  The orchestrator supplies the amount; if a caller
        # omits it, fall back to what the payment had actively applied in the base state (the misallocated cash),
        # so an incomplete plan can never pass just because the context is thinner.
        vamt = context.get("verified_amount_cents")
        if not _is_int(vamt):
            base_applied = [a["amount_cents"] for a in base["allocations"]
                            if a["payment_id"] == pid and a.get("kind", "APPLICATION") == "APPLICATION"
                            and a["status"] == "ACTIVE"]
            vamt = sum(base_applied) if base_applied else None
        if _is_int(vamt):
            applied_v = sum(a["amount_cents"] for a in state["allocations"]
                            if a["payment_id"] == pid and a.get("kind", "APPLICATION") == "APPLICATION"
                            and a["status"] == "ACTIVE" and a["invoice_id"] == vinv)
            if has_cash_op:
                refunded = sum(op.get("amount_cents") for op in plan_ops
                               if op.get("type") == "PROPOSE_REFUND" and op.get("payment_id") == pid and _is_int(op.get("amount_cents")))
                ok = not wrong and applied_v + refunded == vamt
                detail = (f"refund path: {applied_v} applied to {vinv} + {refunded} refunded "
                          f"{'=' if ok else '!='} verified {vamt}" + ("" if not wrong else "; payment still applied to wrong invoice"))
            else:
                ok = applied_v == vamt
                detail = f"{pid} actively applied to {vinv}: {applied_v} {'=' if ok else '!='} verified {vamt}"
            results.append(_check("VERIFIED_ALLOCATION_APPLIED",
                                  "The verified invoice is credited with exactly the verified remittance amount", ok, detail=detail))

        # 14. reminders may only be canceled when their invoice is paid in the resulting state
        base_cols = _by_id(base["collection_actions"], "collection_action_id")
        unjustified = []
        for c in state["collection_actions"]:
            b = base_cols.get(c["collection_action_id"])
            if b and b["status"] == "PENDING" and c["status"] == "CANCELED":
                out = invs.get(c["invoice_id"], {}).get("outstanding_amount_cents")
                if out is None or out > 0:
                    unjustified.append(f"{c['collection_action_id']} ({c['invoice_id']} still owes {out})")
        results.append(_check("REMINDER_CANCELLATION_JUSTIFIED", "A pending reminder is canceled only if its invoice is paid",
                              not unjustified, detail="ok" if not unjustified else "; ".join(unjustified)))

        # 15. plan scope: only the incident's payment / invoices may change
        scope = []
        cust = context.get("customer_id")
        if cust and pays.get(pid, {}).get("customer_id") not in (None, cust):
            scope.append(f"{pid} belongs to {pays[pid]['customer_id']}, not incident customer {cust}")
        for a in state["allocations"]:
            b = base_allocs.get(a["allocation_id"])
            if b is None:
                if a["payment_id"] != pid:
                    scope.append(f"new allocation {a['allocation_id']} for unrelated payment {a['payment_id']}")
                elif a.get("kind", "APPLICATION") == "APPLICATION" and a["invoice_id"] != vinv:
                    scope.append(f"new application {a['allocation_id']} targets {a['invoice_id']}, not verified invoice {vinv}")
            elif b["status"] != a["status"] and a["payment_id"] != pid:
                scope.append(f"allocation {a['allocation_id']} of unrelated payment {a['payment_id']} changed")
        for c in state["collection_actions"]:
            b = base_cols.get(c["collection_action_id"])
            if b and b["status"] != c["status"] and c["invoice_id"] not in incident_invoices:
                scope.append(f"reminder {c['collection_action_id']} on unrelated invoice {c['invoice_id']} changed")
        base_pays = _by_id(base["payments"], "payment_id")
        for p in state["payments"]:
            if p["payment_id"] != pid and p.get("refunded_cents", 0) != base_pays.get(p["payment_id"], {}).get("refunded_cents", 0):
                scope.append(f"refund on unrelated payment {p['payment_id']}")
        results.append(_check("PLAN_SCOPE", "The plan only changes the incident's payment, its allocations and their invoices' reminders",
                              not scope, detail="ok" if not scope else "; ".join(scope)))
    return results


# ---------------------------------------------------------------------------
# Diff + cost
# ---------------------------------------------------------------------------
def _diff(base: dict, state: dict, new_journal_entries: list, external_cash: int, payment_id) -> dict:
    bb, ab = account_balances(base["journal_entries"]), account_balances(state["journal_entries"])
    binv = _by_id(base["invoices"], "invoice_id")
    inv_changes = []
    for inv in state["invoices"]:
        b = binv.get(inv["invoice_id"])
        if b is None:
            continue
        b_status = invoice_status(b, base["as_of"])
        if b["outstanding_amount_cents"] != inv["outstanding_amount_cents"] or b_status != inv["status"]:
            inv_changes.append({
                "invoice_id": inv["invoice_id"],
                "before": {"outstanding_amount_cents": b["outstanding_amount_cents"], "status": b_status},
                "after": {"outstanding_amount_cents": inv["outstanding_amount_cents"], "status": inv["status"]},
            })
    bcol = _by_id(base["collection_actions"], "collection_action_id")
    col_changes = [
        {"collection_action_id": c["collection_action_id"], "invoice_id": c["invoice_id"],
         "before": bcol[c["collection_action_id"]]["status"], "after": c["status"]}
        for c in state["collection_actions"]
        if c["collection_action_id"] in bcol and bcol[c["collection_action_id"]]["status"] != c["status"]
    ]
    return {
        "invoices": inv_changes,
        "cash_before_cents": root_balance(bb, CASH),
        "cash_after_cents": root_balance(ab, CASH),
        "ar_before_cents": root_balance(bb, AR),
        "ar_after_cents": root_balance(ab, AR),
        "unapplied_before_cents": root_balance(bb, UNAPPLIED),
        "unapplied_after_cents": root_balance(ab, UNAPPLIED),
        "payment_allocated_after_cents": active_allocated(state, payment_id) if payment_id else None,
        "collections": col_changes,
        "forecast_before_weighted_cents": (base.get("forecast") or {}).get("weighted_expected_cents"),
        "forecast_after_weighted_cents": (state.get("forecast") or {}).get("weighted_expected_cents"),
        "forecast_before_lines": (base.get("forecast") or {}).get("lines"),
        "forecast_after_lines": (state.get("forecast") or {}).get("lines"),
        "journal_entries_added": new_journal_entries,
        "external_cash_movement_cents": external_cash,
    }


def estimate_cost(plan_ops: list, market: dict | None = None) -> tuple:
    """Operational cost model (integer cents).  The refund float uses the pinned market cost of capital
    (snapshot.context.market.cost_of_capital_bps, e.g. live SOFR via Nimble) when present."""
    market = market or {}
    bps = market.get("cost_of_capital_bps")
    if not _is_int(bps) or bps < 0:
        bps, basis = REFUND_FLOAT_APR_BPS, "default assumption"
    else:
        basis = f"{'SOFR ' if market.get('sofr_effective_date') else ''}{market.get('provider', 'market')} {market.get('mode', '')}".strip()
    breakdown = []
    for op in plan_ops:
        t = op.get("type")
        if t == "PROPOSE_REFUND":
            amt = op.get("amount_cents", 0) if _is_int(op.get("amount_cents")) else 0
            float_cost = amt * bps * REFUND_FLOAT_DAYS // (10000 * 365)
            breakdown += [
                {"item": "Outbound wire / ACH refund fee", "cents": REFUND_WIRE_FEE_CENTS},
                {"item": f"Cost of capital while re-collecting ({REFUND_FLOAT_DAYS}d @ {bps / 100:.2f}% APR, {basis})", "cents": float_cost,
                 "rate_bps": bps, "market_context_id": market.get("context_id")},
                {"item": "Re-collection effort and customer friction", "cents": REFUND_RECOLLECTION_EFFORT_CENTS},
            ]
        elif t in COST_MODEL:
            label, cents = COST_MODEL[t]
            breakdown.append({"item": label, "cents": cents})
    return sum(b["cents"] for b in breakdown), breakdown


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def validate_snapshot(snapshot: dict) -> list:
    errs = []
    if snapshot.get("schema") != SNAPSHOT_SCHEMA:
        errs.append(f"unsupported snapshot schema {snapshot.get('schema')}")
    for k in ("tenant_id", "currency", "as_of", "invoices", "payments", "allocations", "journal_entries", "collection_actions"):
        if k not in snapshot:
            errs.append(f"snapshot missing {k}")
    return errs


def simulate(snapshot: dict, plan: dict) -> dict:
    """Apply plan to a deep copy of snapshot and evaluate invariants.  Pure function."""
    t0 = time.perf_counter()
    errs = validate_snapshot(snapshot)
    base_hash = snapshot_hash(snapshot)
    if errs:
        return {"sim_version": SIM_VERSION, "ok": False, "fatal": errs, "base_snapshot_hash": base_hash}
    ops = plan.get("operations", [])
    expected_plan_hash = plan_hash(snapshot["tenant_id"], plan.get("incident_id", ""), base_hash, ops)
    plan = dict(plan)
    plan_hash_ok = plan.get("plan_hash", expected_plan_hash) == expected_plan_hash
    plan["plan_hash"] = expected_plan_hash
    ctx = _Ctx(snapshot, plan)

    for idx, op in enumerate(ops):
        t = op.get("type")
        if t not in _DISPATCH:
            _fail(ctx, idx, op, f"operation type {t!r} is not in the allowlist {ALLOWED_OPS}")
            continue
        _DISPATCH[t](ctx, idx, op)
    _refresh_statuses(ctx.state)

    base = {k: snapshot[k] for k in ("tenant_id", "currency", "as_of", "invoices", "payments", "allocations",
                                     "journal_entries", "collection_actions", "forecast")}
    invariants = check_invariants(base, ctx.state, ops, snapshot.get("context", {}), ctx.external_cash_movement_cents)
    if ctx.op_errors:
        invariants.insert(0, _check("OPERATIONS_EXECUTABLE", "Every operation is in the allowlist and references valid entities",
                                    False, detail="; ".join(f"op {e['index']} {e['type']}: {e['error']}" for e in ctx.op_errors)))
    else:
        invariants.insert(0, _check("OPERATIONS_EXECUTABLE", "Every operation is in the allowlist and references valid entities",
                                    True, detail=f"{len(ops)} operations executed"))
    if not plan_hash_ok:
        invariants.insert(0, _check("PLAN_HASH_MATCHES", "Plan hash matches its operations and base snapshot", False,
                                    detail="supplied plan_hash does not match recomputed hash"))
    hard_failures = sum(1 for r in invariants if r["severity"] == "HARD" and not r["passed"])
    approval_flags = [r["code"] for r in invariants if r["severity"] == "APPROVAL" and not r["passed"]]
    cost, breakdown = estimate_cost(ops, (snapshot.get("context") or {}).get("market"))
    pid = snapshot.get("context", {}).get("payment_id")
    diff = _diff(base, ctx.state, ctx.new_journal_entries, ctx.external_cash_movement_cents, pid)
    if hard_failures:
        verdict = "FAIL"
    elif approval_flags or ctx.approval_requirements:
        verdict = "REVIEW"
    else:
        verdict = "PASS"
    return {
        "sim_version": SIM_VERSION,
        "ok": True,
        "base_snapshot_hash": base_hash,
        "plan_hash": expected_plan_hash,
        "result_state_hash": state_hash(ctx.state),
        "executed_operations": ctx.executed,
        "op_errors": ctx.op_errors,
        "validation_results": invariants,
        "hard_failures": hard_failures,
        "verdict": verdict,
        "approval_requirements": sorted(set(ctx.approval_requirements + approval_flags)),
        "requests": ctx.requests,
        "diff": diff,
        "estimated_cost_cents": cost,
        "cost_breakdown": breakdown,
        "delta": {
            "new_journal_entries": ctx.new_journal_entries,
            "new_allocations": ctx.new_allocations,
            "allocation_updates": ctx.allocation_updates,
            "collection_updates": ctx.collection_updates,
            "invoice_updates": [
                {"invoice_id": i["invoice_id"], "outstanding_amount_cents": i["outstanding_amount_cents"], "status": i["status"]}
                for i in ctx.state["invoices"]
            ],
            "payment_updates": [
                {"payment_id": p["payment_id"], "refunded_cents": p.get("refunded_cents", 0)}
                for p in ctx.state["payments"] if p.get("refunded_cents")
            ],
            "forecast": ctx.state.get("forecast") if any(o.get("type") == "RECALCULATE_FORECAST" for o in ops) else None,
        },
        "resulting_state": ctx.state,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


def main(argv) -> int:
    if len(argv) < 3:
        sys.stderr.write("usage: rewind_sim.py snapshot.json plan.json [result.json]\n")
        return 2
    with open(argv[1], "r", encoding="utf-8") as f:
        snapshot = json.load(f)
    with open(argv[2], "r", encoding="utf-8") as f:
        plan = json.load(f)
    result = simulate(snapshot, plan)
    out = json.dumps(result, sort_keys=True)
    if len(argv) > 3:
        with open(argv[3], "w", encoding="utf-8") as f:
            f.write(out)
    sys.stdout.write(out)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
