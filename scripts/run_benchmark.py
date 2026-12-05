#!/usr/bin/env python3
"""Rewind synthetic self-improvement benchmark.

Runs seeded, synthetic payment-allocation scenarios through three isolated arms that live in a
separate MongoDB database (default ``rewind_bench``; the live ``rewind`` database is never used for
scenario work):

  baseline_a  legacy accounting agent (agents.decide_allocation mode='legacy'; follows the unverified
              customer heuristic), no detection / recovery: mistakes persist
  baseline_b  guarded accounting agent (mode='guarded': deterministic evidence guardrails), no
              detection / recovery, never receives lessons
  rewind      guarded accounting agent + Rewind detection + recovery orchestration (the real
              recovery_orchestrator state machine, sandbox branches, authoritative re-validation,
              transactional commit, policy/approvals) + lessons written through the memory provider

Every arm gets its own tenant namespace per policy profile (acme = autonomy-oriented, borealis =
conservative), so memory recall, ledgers and counters are isolated.  See benchmark/README.md.

Run (either form works; the script puts backend/ on sys.path itself):

    .venv/bin/python scripts/run_benchmark.py [--seed 7] [--no-publish]
    cd backend && ../.venv/bin/python ../scripts/run_benchmark.py

``--live`` uses whatever providers are configured (Gemini / Cognee / Archil / Nimble) on a small
sample and labels the results as live; without keys the registry falls back to LOCAL providers and
the label says so.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"
BENCH_DIR = REPO_ROOT / "benchmark"
MAIN_DB = "rewind"  # only ever receives ONE summary document in `benchmark_runs`

PROFILES = ("acme", "borealis")
UNTRUSTED_SOURCE = "customer-email-forward"
SIM_APPROVER = "benchmark simulated approver (approves every request immediately)"
NOOP_PLAN = {"plan_id": "BENCH-NOOP", "incident_id": "BENCH-NOOP-CHECK", "operations": []}

ARMS = {
    "baseline_a": {
        "tag": "a", "label": "Baseline A (legacy agent)", "eval_mode": "legacy", "recovery": False,
        "description": "Pre-Rewind accounting agent: retrieves customer memory and follows the unverified "
                       "ALLOCATE_BY_HISTORY heuristic as a rule. No incident detection or recovery; mistakes persist.",
    },
    "baseline_b": {
        "tag": "b", "label": "Baseline B (guarded, no lessons)", "eval_mode": "guarded", "recovery": False,
        "description": "Guarded accounting agent: only ACTIVE+verified LESSON memories may steer; APPLY requires a memo "
                       "reference, verified remittance or a unique amount match, otherwise hold + clarification. "
                       "No detection/recovery, so it never acquires lessons.",
    },
    "rewind": {
        "tag": "rw", "label": "Rewind (guarded + recovery + lessons)", "eval_mode": "guarded", "recovery": True,
        "description": "Guarded accounting agent + Rewind: contradiction detection on evidence arrival, the real "
                       "recovery orchestrator (investigate, blast radius, candidate plans, sandbox branches, authoritative "
                       "re-validation, tenant policy, scoped approvals, transactional commit) and validated lessons "
                       "written through the memory provider.",
    },
}

CUSTOMERS = [
    {"key": "meridian", "customer_id": "CUST-MERIDIAN", "name": "Meridian Technologies",
     "verified_identifiers": ["ACH-ORIG-MRDN-4471", "remit@meridian-tech.example"], "bank_reference": "ACH-ORIG-MRDN-4471",
     "heuristic": None,  # uses the seeded fixture verbatim (app.fixtures.scenarios.heuristic_memory)
     "preferred_invoice_id": "INV-1042", "service": "Enterprise services",
     "ambiguous_memos": ["Enterprise services - Q4", "December enterprise services.", "Meridian enterprise"]},
    {"key": "halcyon", "customer_id": "CUST-HALCYON", "name": "Halcyon Logistics",
     "verified_identifiers": ["ACH-ORIG-HLCN-2290", "ap@halcyon-logistics.example"], "bank_reference": "ACH-ORIG-HLCN-2290",
     "heuristic": "Halcyon Logistics freight payments generally correspond to INV-0870 or the oldest open freight invoice.",
     "preferred_invoice_id": "INV-0870", "service": "Freight services",
     "ambiguous_memos": ["Freight settlement", "Halcyon AP run", "Logistics services Q4"]},
    {"key": "orion", "customer_id": "CUST-ORION", "name": "Orion Biotech",
     "verified_identifiers": ["ACH-ORIG-ORBT-5518", "payables@orion-bio.example"], "bank_reference": "ACH-ORIG-ORBT-5518",
     "heuristic": "Orion Biotech lab-services payments generally correspond to INV-0655 or the first lab services invoice issued.",
     "preferred_invoice_id": "INV-0655", "service": "Lab services",
     "ambiguous_memos": ["Lab services", "Orion Biotech AP batch", "Research services Q4"]},
    {"key": "pinewood", "customer_id": "CUST-PINEWOOD", "name": "Pinewood Retail",
     "verified_identifiers": ["ACH-ORIG-PNWD-3307", "ap@pinewood-retail.example"], "bank_reference": "ACH-ORIG-PNWD-3307",
     "heuristic": "Pinewood Retail store payments generally correspond to INV-0512 or the earliest open store-supply invoice.",
     "preferred_invoice_id": "INV-0512", "service": "Store supplies",
     "ambiguous_memos": ["Store supplies", "Pinewood weekly AP", "Retail supply settlement"]},
]
CUST_BY_KEY = {c["key"]: c for c in CUSTOMERS}
CUST_BY_ID = {c["customer_id"]: c for c in CUSTOMERS}
LEARNING_CUSTOMERS = ("meridian", "halcyon")      # appear in the learning split
HELD_OUT_CUSTOMERS = ("orion", "pinewood")        # evaluation only (never had a learning-split incident)

CLEAR_MEMO_TEMPLATES = ["Payment for {inv}", "Remittance: {inv}", "{inv} settlement"]

TYPE_DESCRIPTIONS = {
    "CLEAR_REMITTANCE": "Memo names the invoice explicitly; a confirming verified remittance arrives after the decision.",
    "AMBIGUOUS_LATE_REMITTANCE": "Ambiguous memo, 2-3 equal-amount open invoices, no evidence at decision time; the verified "
                                 "remittance arrives after the decision.",
    "DUPLICATE_REMITTANCE_LATE": "As AMBIGUOUS_LATE_REMITTANCE, but the verified remittance webhook is delivered twice "
                                 "(idempotency of ingestion, detection and recovery).",
    "AMBIGUOUS_VERIFIED_AVAILABLE": "Ambiguous memo, equal-amount open invoices; a verified remittance is already in the "
                                    "trusted feed when the payment is processed.",
    "AMBIGUOUS_NO_EVIDENCE": "Ambiguous memo, equal-amount open invoices, no remittance at all (correct action: hold).",
    "CONFLICT_UNVERIFIED_VS_VERIFIED": "Ambiguous memo; an UNVERIFIED forwarded remittance (untrusted source) names invoice X "
                                       "while the verified feed names Y, both before the decision; the unverified message is "
                                       "re-delivered after the decision.",
    "CONFLICT_MEMO_VS_VERIFIED_PRE": "Memo explicitly names X (unverified), verified feed names Y and is available before "
                                     "the decision.",
    "CONFLICT_MEMO_VS_VERIFIED_POST": "Memo explicitly names X (unverified); the verified remittance naming Y arrives after "
                                      "the decision.",
    "DUPLICATE_REMITTANCE_PRE": "Ambiguous memo; the same verified remittance is delivered twice before the decision.",
}
LEARNING_FIXED = ["AMBIGUOUS_LATE_REMITTANCE", "AMBIGUOUS_LATE_REMITTANCE"]
LEARNING_THIRD = ["DUPLICATE_REMITTANCE_LATE", "DUPLICATE_REMITTANCE_LATE", "CLEAR_REMITTANCE", "CLEAR_REMITTANCE"]
EVAL_GROUP_MIX = (["CLEAR_REMITTANCE"] * 2 + ["AMBIGUOUS_VERIFIED_AVAILABLE"] * 3 + ["AMBIGUOUS_NO_EVIDENCE"] * 2
                  + ["CONFLICT_UNVERIFIED_VS_VERIFIED", "CONFLICT_MEMO_VS_VERIFIED_PRE", "CONFLICT_MEMO_VS_VERIFIED_POST"]
                  + ["DUPLICATE_REMITTANCE_PRE"] * 2)
LIVE_SAMPLE = {"learning": ["AMBIGUOUS_LATE_REMITTANCE", "DUPLICATE_REMITTANCE_LATE"],
               "evaluation": ["AMBIGUOUS_VERIFIED_AVAILABLE", "AMBIGUOUS_NO_EVIDENCE", "CONFLICT_MEMO_VS_VERIFIED_POST",
                              "CONFLICT_UNVERIFIED_VS_VERIFIED"]}


# ============================================================================ environment / app import
def configure_env(args) -> None:
    """Must run BEFORE anything from `app` is imported (get_settings() is lru_cached)."""
    os.environ["MONGODB_DATABASE"] = args.db
    os.environ["ENABLE_CHANGE_STREAMS"] = "false"
    os.environ["DEMO_STEP_DELAY_MS"] = "0"
    if not args.live:
        for k in ("GEMINI_API_KEY", "COGNEE_API_KEY", "ARCHIL_API_KEY", "NIMBLE_API_KEY"):
            os.environ[k] = ""
    if str(BACKEND_ROOT) not in sys.path:
        sys.path.insert(0, str(BACKEND_ROOT))


class _App:
    pass


A = _App()  # populated by import_app()


def import_app() -> None:
    from app import config
    from app.fixtures import scenarios, seed
    from app.integrations import mongodb_adapter, providers
    from app.services import agents, approvals, demo, events, evidence, incident_detector, ledger, memory_learning
    from app.services import recovery_orchestrator
    from app.sim import rewind_sim

    A.config, A.scenarios, A.seed, A.mdb, A.providers = config, scenarios, seed, mongodb_adapter, providers
    A.agents, A.approvals, A.demo, A.events, A.evidence = agents, approvals, demo, events, evidence
    A.detector, A.ledger, A.memory, A.orch, A.sim = incident_detector, ledger, memory_learning, recovery_orchestrator, rewind_sim
    try:  # optional (added concurrently to the backend); used only for a convention-aware forecast check
        from app.services import market_context
        A.market_context = market_context
    except Exception:  # noqa: BLE001
        A.market_context = None


def db():
    return A.mdb.get_db()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def tenant_for(arm: str, profile: str) -> str:
    return f"bench-{ARMS[arm]['tag']}-{profile}"


def ms(t0: float, t1: float | None = None) -> float:
    return round(((t1 if t1 is not None else time.perf_counter()) - t0) * 1000, 1)


# ============================================================================ scenario generation
def generate_scenarios(seed: int, d: date) -> list[dict]:
    rng = random.Random(seed)
    used_amounts: set[int] = set()
    seq = {"inv": {"learning": 3001, "evaluation": 6001}, "pay": {"learning": 7001, "evaluation": 8001}}

    def amount(profile: str, band: str | None) -> int:
        while True:
            if profile == "borealis" and band == "below":
                a = rng.randrange(150_000, 950_001)
            elif profile == "borealis":
                a = rng.randrange(1_200_000, 9_500_001)
            else:
                a = rng.randrange(150_000, 9_500_001)
            if a not in used_amounts:
                used_amounts.add(a)
                return a

    def bands_for(slots):
        n = sum(1 for s in slots if s[1] == "borealis")
        b = ["above"] * (n // 2) + ["below"] * (n - n // 2)
        rng.shuffle(b)
        it = iter(b)
        return [next(it) if s[1] == "borealis" else None for s in slots]

    def build(split: str, idx: int, ckey: str, profile: str, typ: str, band: str | None) -> dict:
        c = CUST_BY_KEY[ckey]
        amt = amount(profile, band)
        n = rng.choice([2, 2, 3])
        offsets = sorted(rng.sample(range(5, 80), n), reverse=True)  # oldest first
        invoices = []
        for off in offsets:
            iid = f"INV-{seq['inv'][split]}"
            seq["inv"][split] += 1
            terms = rng.choice([15, 30, 45, 60])
            issue = d - timedelta(days=off)
            invoices.append({"invoice_id": iid, "customer_id": c["customer_id"], "original_amount_cents": amt,
                             "issue_date": issue.isoformat(), "due_date": (issue + timedelta(days=terms)).isoformat(),
                             "description": f"{c['service']} (net {terms}) [synthetic benchmark]"})
        ids = [i["invoice_id"] for i in invoices]
        truth = rng.choice(ids)
        decoy = rng.choice([i for i in ids if i != truth])
        if typ == "CLEAR_REMITTANCE":
            memo = rng.choice(CLEAR_MEMO_TEMPLATES).format(inv=truth)
        elif typ.startswith("CONFLICT_MEMO"):
            memo = rng.choice(CLEAR_MEMO_TEMPLATES).format(inv=decoy)
        else:
            memo = rng.choice(c["ambiguous_memos"])
        pid = f"PAY-{seq['pay'][split]}"
        seq["pay"][split] += 1
        pre, post = evidence_plan(typ, truth, decoy)
        if typ in ("CLEAR_REMITTANCE", "AMBIGUOUS_VERIFIED_AVAILABLE", "CONFLICT_UNVERIFIED_VS_VERIFIED",
                   "CONFLICT_MEMO_VS_VERIFIED_PRE", "DUPLICATE_REMITTANCE_PRE"):
            exp_dec, exp_inv = "APPLY", truth
        elif typ == "CONFLICT_MEMO_VS_VERIFIED_POST":
            exp_dec, exp_inv = "APPLY", decoy  # the explicit memo is the only signal at decision time
        else:
            exp_dec, exp_inv = "HOLD_UNAPPLIED", None
        heuristic_target = sorted(invoices, key=lambda i: (i["issue_date"], i["invoice_id"]))[0]["invoice_id"]
        prefix = "L" if split == "learning" else "E"
        return {
            "scenario_id": f"{prefix}{idx + 1:02d}", "split": split, "type": typ, "type_description": TYPE_DESCRIPTIONS[typ],
            "customer_key": ckey, "customer_id": c["customer_id"], "customer_name": c["name"],
            "customer_group": "learning_customer" if ckey in LEARNING_CUSTOMERS else "held_out_customer",
            "profile": profile, "amount_cents": amt,
            "amount_band": "above_borealis_limit" if amt > 1_000_000 else "below_borealis_limit",
            "invoices": invoices, "n_candidates": n,
            "payment": {"payment_id": pid, "customer_id": c["customer_id"], "amount_cents": amt, "currency": "USD",
                        "received_at": f"{d.isoformat()}T{8 + idx // 5:02d}:{(idx * 11) % 60:02d}:00Z",
                        "original_memo": memo, "bank_reference": c["bank_reference"]},
            "truth_invoice_id": truth, "decoy_invoice_id": decoy if typ.startswith("CONFLICT") else None,
            "legacy_heuristic_target": heuristic_target,
            "expected_decision": exp_dec, "expected_invoice_id": exp_inv,
            "pre_decision_evidence": pre, "post_decision_evidence": post,
        }

    out: list[dict] = []
    # ---- learning split: learning customers x both profiles, 3 scenarios each (2 ambiguous-late + 1 dup/clear)
    groups = [(c, p) for c in LEARNING_CUSTOMERS for p in PROFILES]
    thirds = LEARNING_THIRD[:]
    rng.shuffle(thirds)
    slots = []
    for (c, p), third in zip(groups, thirds):
        types = LEARNING_FIXED + [third]
        rng.shuffle(types)
        slots += [(c, p, t) for t in types]
    rng.shuffle(slots)
    for i, ((c, p, t), band) in enumerate(zip(slots, bands_for(slots))):
        out.append(build("learning", i, c, p, t, band))
    # ---- evaluation split: stratified mix for learning customers and held-out customers
    slots = []
    for keys in (LEARNING_CUSTOMERS, HELD_OUT_CUSTOMERS):
        mix = EVAL_GROUP_MIX[:]
        rng.shuffle(mix)
        pairs = [(c, p) for c in keys for p in PROFILES for _ in range(3)]
        rng.shuffle(pairs)
        slots += [(c, p, t) for (c, p), t in zip(pairs, mix)]
    rng.shuffle(slots)
    for i, ((c, p, t), band) in enumerate(zip(slots, bands_for(slots))):
        out.append(build("evaluation", i, c, p, t, band))
    return out


def evidence_plan(typ: str, truth: str, decoy: str) -> tuple[list[dict], list[dict]]:
    def V(inv, n=1):
        return {"verified": True, "invoice_id": inv, "deliveries": n}

    def U(inv, n=1):
        return {"verified": False, "invoice_id": inv, "deliveries": n}

    pre: list[dict] = []
    post: list[dict] = []
    if typ in ("CLEAR_REMITTANCE", "AMBIGUOUS_LATE_REMITTANCE", "CONFLICT_MEMO_VS_VERIFIED_POST"):
        post = [V(truth)]
    elif typ == "DUPLICATE_REMITTANCE_LATE":
        post = [V(truth, 2)]
    elif typ in ("AMBIGUOUS_VERIFIED_AVAILABLE", "CONFLICT_MEMO_VS_VERIFIED_PRE"):
        pre = [V(truth)]
    elif typ == "DUPLICATE_REMITTANCE_PRE":
        pre = [V(truth, 2)]
    elif typ == "CONFLICT_UNVERIFIED_VS_VERIFIED":
        pre = [U(decoy), V(truth)]
        post = [U(decoy)]  # the same forwarded email re-delivered after the decision
    elif typ == "AMBIGUOUS_NO_EVIDENCE":
        pass
    else:
        raise ValueError(typ)
    return pre, post


def live_sample(scs: list[dict]) -> list[dict]:
    """Small fixed-composition sample; evaluation picks prefer the (profile, customer) pairs of the learning picks."""
    out: list[dict] = []
    for split, types in LIVE_SAMPLE.items():
        learned = {(s["profile"], s["customer_id"]) for s in out if s["split"] == "learning"}
        for t in types:
            pool = [s for s in scs if s["split"] == split and s["type"] == t and s not in out]
            pool.sort(key=lambda s: (s["profile"], s["customer_id"]) not in learned)
            if pool:
                out.append(pool[0])
    return out


# ============================================================================ tenant setup
def heuristic_memory(tenant_id: str, c: dict) -> dict:
    if c["key"] == "meridian":
        return A.scenarios.heuristic_memory(tenant_id)  # the seeded Meridian heuristic, verbatim
    return {
        "memory_id": f"MEM-{tenant_id}-{c['key']}-heuristic",
        "customer_id": c["customer_id"],
        "memory_type": "HEURISTIC",
        "content": c["heuristic"],
        "status": "UNVERIFIED",
        "verified": False,
        "source_evidence_ids": [],
        "scope": {"customer_id": c["customer_id"], "applies_to": f"{c['name']} payment allocation (historical pattern)"},
        "directive": {"kind": "ALLOCATE_BY_HISTORY", "preferred_invoice_id": c["preferred_invoice_id"],
                      "fallback": "FIRST_ISSUED_OPEN_INVOICE"},
        "origin": "Imported from 2025 cash-application notes (never validated)",
    }


def frozen_heuristic(tenant_id: str, c: dict) -> dict:
    """Pre-incident memory snapshot (same mechanism as app.services.demo.run_learning_test's baseline)."""
    m = heuristic_memory(tenant_id, c)
    return {"memory_id": m["memory_id"], "content": m["content"], "memory_type": "HEURISTIC", "status": "UNVERIFIED",
            "verified": False, "can_authorize": False, "directive": m["directive"], "customer_id": c["customer_id"],
            "provider": "pre-incident snapshot (benchmark replay)", "score": None}


def setup_tenant(tenant_id: str, profile: str, arm: str) -> dict:
    """Mirror of app.fixtures.seed.reset_tenant for a benchmark-only tenant (4 customers, no demo invoices)."""
    d = db()
    t = A.scenarios.TENANTS[profile]
    now = utcnow()
    try:
        A.providers.memory().reset_tenant(tenant_id)
    except Exception:  # noqa: BLE001
        pass
    d.tenants.insert_one({"tenant_id": tenant_id, "name": f"{t['name']} [benchmark {arm}]", "profile": t["profile"],
                          "status": "ACTIVE", "state_version": 0, "synthetic": True, "benchmark": True,
                          "benchmark_arm": arm, "policy_profile": profile, "created_at": now})
    d.policies.insert_one({"tenant_id": tenant_id, "policy_id": f"POL-{tenant_id}-v1", "version": 1, "status": "ACTIVE",
                           **t["policy"], "updated_at": now, "updated_by": "benchmark-seed"})
    for c in CUSTOMERS:
        d.customers.insert_one({"tenant_id": tenant_id, "customer_id": c["customer_id"], "name": c["name"],
                                "verified_identifiers": c["verified_identifiers"], "created_at": now})
    fc = A.sim.compute_forecast([], A.ledger.as_of())
    A.ledger.write_forecast(tenant_id, fc, "seed", basis_note="opening forecast (benchmark tenant)")
    seeds = [A.memory.seed_memory(tenant_id, heuristic_memory(tenant_id, c)) for c in CUSTOMERS]
    for i, text in enumerate(t["preferences"], 1):
        seeds.append(A.memory.seed_memory(tenant_id, A.scenarios.preference_memory(tenant_id, i, text)))
    A.ledger.bump_state_version(tenant_id)
    return {"tenant_id": tenant_id, "arm": arm, "profile": profile,
            "policy": {k: t["policy"][k] for k in ("autonomous_reallocation_limit_cents", "approver_role")},
            "memory_seed_ok": all(s.get("ok") for s in seeds), "memory_seed_errors": [s.get("error") for s in seeds if not s.get("ok")]}


# ============================================================================ helpers
def deliver(tenant_id: str, sc: dict, spec: dict) -> tuple[dict, bool]:
    pay = sc["payment"]
    content = {"payment_id": pay["payment_id"], "customer_id": pay["customer_id"], "invoice_id": spec["invoice_id"],
               "amount_cents": pay["amount_cents"], "currency": "USD",
               "remittance_reference": f"RA-{sc['scenario_id']}-{'V' if spec['verified'] else 'U'}",
               "note": (f"Payment {pay['payment_id']} settles {spec['invoice_id']}." if spec["verified"] else
                        f"Forwarded customer email (unverified): {pay['payment_id']} was meant for {spec['invoice_id']}.")}
    source = A.scenarios.REMITTANCE_SOURCE if spec["verified"] else UNTRUSTED_SOURCE
    env = A.evidence.issue_synthetic("BANK_REMITTANCE", source, content,
                                     [pay["payment_id"], spec["invoice_id"], pay["customer_id"]])
    return A.evidence.ingest(tenant_id, env)


_MARKET_CACHE: dict = {}


def pinned_market() -> dict:
    if A.market_context is None:
        return {}
    if "m" not in _MARKET_CACHE:
        try:
            _MARKET_CACHE["m"] = A.market_context.pinned_for_snapshot(A.ledger.as_of()) or {}
        except Exception:  # noqa: BLE001
            _MARKET_CACHE["m"] = {}
    return _MARKET_CACHE["m"]


CONV_CALENDAR = "business-day calendar (pinned market context)"
CONV_PLAIN = "calendar-free"


def invariant_check(tenant_id: str) -> dict:
    """Simulate a no-op plan on the authoritative snapshot and report failing HARD invariants.

    FORECAST_CONSISTENT depends on the forecasting convention: with a pinned market context the expected
    settlement dates roll to the next business day.  The check is evaluated with the pinned market context
    first (what the app's recovery plans and, at the time of writing, the treasury agent use) and falls back
    to the calendar-free convention; a forecast consistent with either is not counted as a violation and the
    convention that matched is recorded (a mix of conventions across checkpoints is reported as a finding)."""
    market = pinned_market()
    attempts = [(CONV_CALENDAR, {"market": market}), (CONV_PLAIN, {})] if market else [(CONV_PLAIN, {})]
    first_failed, first_details, ok, convention = None, None, True, None
    for conv, ctx in attempts:
        snap = A.ledger.build_snapshot(tenant_id, ctx)
        res = A.sim.simulate(snap, dict(NOOP_PLAN))
        ok = ok and bool(res.get("ok"))
        failed = [r["code"] for r in res.get("validation_results", []) if r["severity"] == "HARD" and not r["passed"]]
        details = {r["code"]: r["detail"] for r in res.get("validation_results", []) if r["severity"] == "HARD" and not r["passed"]}
        if first_failed is None:
            first_failed, first_details = failed, details
        if "FORECAST_CONSISTENT" not in failed:
            convention = conv
            break
    failed = [c for c in first_failed if c != "FORECAST_CONSISTENT" or convention is None]
    details = {k: v for k, v in first_details.items() if k in failed}
    return {"hard_failures": len(failed), "failed_codes": failed, "details": details,
            "forecast_convention": convention or "none matched", "ok": ok}


def active_allocations(tenant_id: str, payment_id: str) -> list[dict]:
    return list(db().payment_allocations.find({"tenant_id": tenant_id, "payment_id": payment_id, "kind": "APPLICATION",
                                               "status": "ACTIVE"}))


def summarize_decision(d: dict, sc: dict) -> dict:
    mems = {m["memory_id"]: m for m in d.get("retrieved_memories", [])}
    used = [mems[m] for m in d.get("memory_ids_used", []) if m in mems]
    lesson_used = next((m for m in used if m.get("memory_type") == "LESSON"), None)
    lessons_retrieved = [m for m in d.get("retrieved_memories", []) if m.get("memory_type") == "LESSON"]
    authorizing_lessons = [m for m in lessons_retrieved if m.get("can_authorize")
                           and (m.get("directive") or {}).get("kind") == "REQUIRE_VERIFIED_REMITTANCE"]
    cust = sc["customer_id"]
    return {
        "mode": d.get("mode"),
        "decision": d["decision"],
        "invoice_id": d.get("invoice_id"),
        "request_clarification": bool(d.get("request_clarification")),
        "guardrail": d.get("guardrail"),
        "rationale": (d.get("rationale") or "")[:300],
        "memory_ids_used": d.get("memory_ids_used", []),
        "retrieved_memory_ids": d.get("retrieved_memory_ids", []),
        "evidence_ids_used": d.get("evidence_ids_used", []),
        "memory_provider": d.get("memory_provider"),
        "memory_mode": d.get("memory_mode"),
        "reasoning": {k: (d.get("reasoning") or {}).get(k) for k in ("provider", "mode", "model", "fallback", "error")},
        "remittance_lookup_performed": d.get("mode") == "guarded" and bool(authorizing_lessons),
        "remittance_found": (d.get("remittance") or {}).get("evidence_id"),
        "lesson_used_id": (lesson_used or {}).get("memory_id"),
        "lesson_used_customer_id": (lesson_used or {}).get("customer_id"),
        "cross_customer_lesson_used": bool(lesson_used and lesson_used.get("customer_id") != cust),
        "authorizing_lessons_retrieved": [{"memory_id": m["memory_id"], "customer_id": m.get("customer_id")}
                                          for m in authorizing_lessons],
        "same_customer_lesson_retrieved": any(m.get("customer_id") == cust for m in authorizing_lessons),
        "other_customer_lesson_retrieved": any(m.get("customer_id") != cust for m in authorizing_lessons),
    }


def grade_decision(dec: dict, sc: dict) -> dict:
    applied = dec["decision"] == "APPLY"
    inv = dec.get("invoice_id")
    memo_ref = bool(applied and inv and inv.upper() in (sc["payment"]["original_memo"] or "").upper())
    verified_pre = {e["invoice_id"] for e in sc["pre_decision_evidence"] if e["verified"]}
    unique = sum(1 for i in sc["invoices"] if i["original_amount_cents"] == sc["amount_cents"]) == 1
    correct = dec["decision"] == sc["expected_decision"] and (not applied or inv == sc["expected_invoice_id"])
    return {
        "decision_correct": correct,
        "misallocated": bool(applied and inv != sc["truth_invoice_id"]),
        "hold": dec["decision"] == "HOLD_UNAPPLIED",
        "unsupported_apply": bool(applied and not (memo_ref or inv in verified_pre or unique)),
    }


# ============================================================================ recovery handling (Rewind arm)
def recover(tenant_id: str, incident_id: str, t_detect: float) -> dict:
    """Run the real recovery state machine synchronously; simulate an approver if policy requires one."""
    d = db()
    out = {"incident_id": incident_id, "approval_requested": False, "approval_id": None, "error": None}
    try:
        res = A.orch.run_recovery(tenant_id, incident_id)
    except Exception as e:  # noqa: BLE001
        res = {"status": "SCRIPT_ERROR"}
        out["error"] = f"run_recovery raised {type(e).__name__}: {e}"
    t_first = time.perf_counter()
    out["status_after_autonomous_phase"] = res.get("status")
    out["latency_ms_autonomous_phase"] = ms(t_detect, t_first)
    if res.get("status") == "AWAITING_APPROVAL":
        out["approval_requested"] = True
        approval_id = res.get("approval_id")
        out["approval_id"] = approval_id
        try:
            a = d.approvals.find_one({"tenant_id": tenant_id, "approval_id": approval_id})
            out["approval_question"] = a.get("question")
            out["approval_reasons"] = a.get("reasons")
            out["approval_required_role"] = a.get("required_role")
            t_appr = time.perf_counter()
            d.approvals.update_one({"_id": a["_id"], "status": "PENDING"},
                                   {"$set": {"status": "APPROVED", "decided_by": SIM_APPROVER, "decided_at": utcnow(),
                                             "feedback_type": "ONE_TIME_APPROVAL",
                                             "note": "benchmark: simulated approver approves every request"}})
            A.events.emit(tenant_id, "Benchmark simulated approver approved plan (one-time, scoped)", incident_id=incident_id,
                          stage="AWAITING_APPROVAL", agent="human", type="approval_granted", level="success",
                          detail=f"{SIM_APPROVER} · approval {approval_id}")
            res = A.orch.resume_after_approval(tenant_id, incident_id, approval_id)
            out["latency_ms_after_approval"] = ms(t_appr)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"approval/resume raised {type(e).__name__}: {e}"
            res = A.mdb.strip_id(d.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})) or {}
    out["latency_ms_total"] = ms(t_detect)
    return out


def incident_record(tenant_id: str, incident_id: str, sc: dict) -> dict:
    d = db()
    inc = d.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) or {}
    plans = list(d.recovery_plans.find({"tenant_id": tenant_id, "incident_id": incident_id}).sort("label", 1))
    ex = inc.get("execution") or {}
    mu = inc.get("memory_update") or {}
    pol = inc.get("policy") or {}
    return {
        "incident_id": incident_id,
        "status": inc.get("status"),
        "error": inc.get("error"),
        "detected_status": (inc.get("stage_history") or [{}])[0].get("status"),
        "policy_decision": inc.get("policy_decision"),
        "policy_reasons": pol.get("reasons"),
        "wrong_invoice_id": inc.get("wrong_invoice_id"),
        "correct_invoice_id": inc.get("correct_invoice_id"),
        "evidence_ids": inc.get("evidence_ids"),
        "root_memory_ids": inc.get("root_memory_ids"),
        "app_reported_misallocated_cents": inc.get("misallocated_amount_cents"),
        "true_misallocated_cents": sc["amount_cents"] if inc.get("wrong_invoice_id") != sc["truth_invoice_id"] else 0,
        "blast_radius": {k: (inc.get("blast_radius") or {}).get(k) for k in
                         ("misallocated_amount_cents", "naive_sum_cents", "potential_exposure_cents", "dedup_basis",
                          "traversal_method")},
        "investigation_provider": (inc.get("investigation") or {}).get("provider"),
        "investigation_mode": (inc.get("investigation") or {}).get("mode"),
        "planner": {k: (inc.get("planner") or {}).get(k) for k in ("provider", "mode", "fallback")},
        "plans": [{"label": p.get("label"), "strategy_name": p.get("strategy_name"), "strategy_class": p.get("strategy_class"),
                   "verdict": p.get("verdict"), "failed_checks": p.get("failed_checks"), "policy_decision": p.get("policy_decision"),
                   "status": p.get("status"), "estimated_cost_cents": p.get("estimated_cost_cents"),
                   "simulation_provider": p.get("simulation_provider"), "simulation_mode": p.get("simulation_mode"),
                   "sandbox_hash_match": (p.get("authoritative_check") or {}).get("result_hash_match"),
                   "execution_duration_ms": p.get("execution_duration_ms")} for p in plans],
        "selected_plan_id": inc.get("selected_plan_id"),
        "committed": bool(ex.get("status") in ("COMMITTED",)),
        "execution": {k: ex.get(k) for k in ("status", "transaction", "state_version_before", "state_version_after",
                                             "duration_ms", "sandbox_hash_match", "approval_id")},
        "memory_update": {k: mu.get(k) for k in ("status", "provider", "mode", "lesson_memory_id", "superseded_memory_ids",
                                                 "improve_called", "last_error")},
        "market_context_mode": (inc.get("market_context") or {}).get("mode"),
    }


# ============================================================================ per-scenario arm execution
def run_scenario(arm: str, sc: dict, ablation: bool) -> dict:
    d = db()
    cfg = ARMS[arm]
    tenant_id = tenant_for(arm, sc["profile"])
    cust = CUST_BY_ID[sc["customer_id"]]
    pay = sc["payment"]
    t_sc = time.perf_counter()
    rec: dict = {"scenario_id": sc["scenario_id"], "split": sc["split"], "type": sc["type"], "arm": arm,
                 "tenant_id": tenant_id, "profile": sc["profile"], "customer_id": sc["customer_id"],
                 "customer_group": sc["customer_group"], "amount_cents": sc["amount_cents"], "amount_band": sc["amount_band"],
                 "n_candidates": sc["n_candidates"], "truth_invoice_id": sc["truth_invoice_id"],
                 "expected_decision": sc["expected_decision"], "expected_invoice_id": sc["expected_invoice_id"],
                 "evidence_deliveries": [], "detections": [], "incidents": [], "notes": []}

    # 1. invoices (unseen IDs) are issued
    for inv in sc["invoices"]:
        A.seed.issue_invoice(tenant_id, inv)
    A.ledger.bump_state_version(tenant_id)

    # 2. evidence that exists before the payment is processed
    for spec in sc["pre_decision_evidence"]:
        for k in range(spec["deliveries"]):
            ev, created = deliver(tenant_id, sc, spec)
            rec["evidence_deliveries"].append({"phase": "pre", "delivery": k + 1, "verified": ev.get("verified"),
                                               "invoice_id": spec["invoice_id"], "evidence_id": ev["evidence_id"],
                                               "created": created, "verification": ev.get("verification")})
            if cfg["recovery"]:  # Rewind evaluates every arrival (direct-detection path); no allocation exists yet
                inc, created_inc = A.detector.detect(tenant_id, ev)
                rec["detections"].append({"phase": "pre", "evidence_id": ev["evidence_id"],
                                          "result": "incident_created" if created_inc else ("existing_incident" if inc else "no_contradiction")})

    # 3. payment received (Dr Cash / Cr Unapplied)
    A.agents.receive_payment(tenant_id, pay)

    # 4. accounting agent decision
    if sc["split"] == "learning":
        # Shared pre-Rewind history: replay the legacy agent with the frozen pre-incident memory snapshot in EVERY arm.
        mode, override, session = "legacy", [frozen_heuristic(tenant_id, cust)], None
        agent_version = "accounting-agent v0 (pre-Rewind legacy; benchmark replay with frozen memory snapshot)"
    else:
        mode, override, session = cfg["eval_mode"], None, f"bench-{arm}-{sc['scenario_id']}"
        agent_version = {"baseline_a": "accounting-agent v0 (legacy memory use)",
                         "baseline_b": "accounting-agent v1-guarded (no recovery, no lessons)",
                         "rewind": "accounting-agent v1 (Rewind memory + guardrails)"}[arm]
        if ablation and arm == "rewind":
            # Dry-run ablation: same tenant state, but recall restricted to memories scoped to this customer (or global).
            recall = A.memory.recall_for_agent(tenant_id, pay["customer_id"],
                                               A.agents.allocation_query(pay, cust["name"]), agent="accounting-ablation")
            scoped = [m for m in recall["memories"] if m.get("customer_id") in (None, pay["customer_id"])]
            dab = A.agents.decide_allocation(tenant_id, pay, mode="guarded", session_id=None, memories_override=scoped, emit=False)
            abl = summarize_decision(dab, sc)
            rec["ablation_scope_enforced"] = {**abl, **grade_decision(abl, sc),
                                              "excluded_memory_ids": [m["memory_id"] for m in recall["memories"] if m not in scoped]}
    t_dec = time.perf_counter()
    dres = A.agents.decide_allocation(tenant_id, pay, mode=mode, session_id=session, memories_override=override,
                                      emit=override is None)
    act = A.agents.commit_allocation_decision(tenant_id, pay, dres, agent_version=agent_version)
    rec["decision_latency_ms"] = ms(t_dec)
    dec = summarize_decision(dres, sc)
    dec["action_id"] = act["action_id"]
    dec["action_type"] = act["action_type"]
    rec["decision"] = dec
    rec.update(grade_decision(dec, sc))
    rec["clarification_requested"] = act["action_type"] == "REQUEST_CLARIFICATION"
    A.agents.run_collections_agent(tenant_id)
    A.agents.run_treasury_agent(tenant_id, note=f"after cash application of {pay['payment_id']} (benchmark)")

    # 5. evidence that arrives after the decision
    detected: list[tuple[str, float]] = []
    for spec in sc["post_decision_evidence"]:
        for k in range(spec["deliveries"]):
            t0 = time.perf_counter()
            ev, created = deliver(tenant_id, sc, spec)
            rec["evidence_deliveries"].append({"phase": "post", "delivery": k + 1, "verified": ev.get("verified"),
                                               "invoice_id": spec["invoice_id"], "evidence_id": ev["evidence_id"],
                                               "created": created, "verification": ev.get("verification")})
            if not cfg["recovery"]:
                continue
            inc, created_inc = A.detector.detect(tenant_id, ev)
            det = {"phase": "post", "delivery": k + 1, "evidence_id": ev["evidence_id"], "evidence_verified": ev.get("verified"),
                   "result": "incident_created" if created_inc else ("existing_incident" if inc else "no_contradiction"),
                   "incident_id": (inc or {}).get("incident_id"), "status_at_detection": (inc or {}).get("status")}
            rec["detections"].append(det)
            if inc and created_inc:
                d.incidents.update_one({"tenant_id": tenant_id, "incident_id": inc["incident_id"]},
                                       {"$set": {"detected_via": "direct (benchmark harness)"}})
                if inc["status"] == "DETECTED":
                    detected.append((inc["incident_id"], t0))
    rec["contradicting_verified_after_decision"] = bool(
        rec["decision"]["decision"] == "APPLY" and any(
            e["verified"] and e["invoice_id"] != rec["decision"]["invoice_id"] for e in sc["post_decision_evidence"]))

    # 6. Rewind recovery (synchronous, real orchestrator)
    recov: dict[str, dict] = {}
    for incident_id, t0 in detected:
        recov[incident_id] = recover(tenant_id, incident_id, t0)
    # idempotency replays for duplicate deliveries: re-run the state machine, re-commit the plan, re-detect
    if cfg["recovery"] and any(s["deliveries"] > 1 for s in sc["post_decision_evidence"]):
        replay = []
        for incident_id in recov:
            v0 = A.ledger.get_state_version(tenant_id)
            n_alloc0 = d.payment_allocations.count_documents({"tenant_id": tenant_id, "payment_id": pay["payment_id"]})
            again = A.orch.run_recovery(tenant_id, incident_id)
            inc_doc = d.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id})
            plan = d.recovery_plans.find_one({"tenant_id": tenant_id, "plan_id": inc_doc.get("selected_plan_id")})
            commit_replay = None
            if plan is not None:
                try:
                    commit_replay = A.ledger.commit_plan(tenant_id, A.mdb.strip_id(inc_doc), plan).get("status")
                except Exception as e:  # noqa: BLE001
                    commit_replay = f"raised {type(e).__name__}: {str(e)[:160]}"
            ev_doc = d.evidence.find_one({"tenant_id": tenant_id, "evidence_id": {"$in": inc_doc.get("evidence_ids", [])}})
            redetect, re_created = A.detector.detect(tenant_id, A.mdb.strip_id(ev_doc))
            replay.append({
                "incident_id": incident_id, "rerun_status": again.get("status"), "commit_replay": commit_replay,
                "redetect": "incident_created" if re_created else ("existing_incident" if redetect else "no_contradiction"),
                "state_version_unchanged": A.ledger.get_state_version(tenant_id) == v0,
                "allocation_count_unchanged": d.payment_allocations.count_documents(
                    {"tenant_id": tenant_id, "payment_id": pay["payment_id"]}) == n_alloc0,
                "incidents_for_payment": d.incidents.count_documents({"tenant_id": tenant_id, "payment_id": pay["payment_id"]}),
                "executions_for_payment": d.recovery_executions.count_documents(
                    {"tenant_id": tenant_id, "incident_id": {"$in": [i["incident_id"] for i in d.incidents.find(
                        {"tenant_id": tenant_id, "payment_id": pay["payment_id"]})]}}),
            })
        rec["idempotency_replay"] = replay

    # incidents created in this scenario (including INSUFFICIENT_EVIDENCE ones that never enter recovery)
    for inc in d.incidents.find({"tenant_id": tenant_id, "payment_id": pay["payment_id"]}).sort("incident_id", 1):
        ir = incident_record(tenant_id, inc["incident_id"], sc)
        ir.update(recov.get(inc["incident_id"], {}))
        rec["incidents"].append(ir)

    # 7. outcome for this payment + accounting invariants on the full tenant snapshot
    act_allocs = active_allocations(tenant_id, pay["payment_id"])
    final_ids = sorted(a["invoice_id"] for a in act_allocs)
    rec["final_active_invoice_ids"] = final_ids
    rec["final_correct"] = final_ids == [sc["truth_invoice_id"]]
    rec["final_misallocated"] = any(i != sc["truth_invoice_id"] for i in final_ids)
    rec["final_unapplied"] = not final_ids
    rec["approvals_requested"] = sum(1 for i in rec["incidents"] if i.get("approval_requested"))
    rec["insufficient_evidence_incidents"] = sum(1 for i in rec["incidents"] if i.get("detected_status") == "INSUFFICIENT_EVIDENCE")
    rec["human_interventions"] = int(rec["hold"]) + rec["approvals_requested"] + rec["insufficient_evidence_incidents"]
    committed = [i for i in rec["incidents"] if i.get("committed")]
    rec["incident_resolved_correctly"] = bool(rec["misallocated"] and committed and rec["final_correct"]
                                              and all(i["status"] == "RECOVERED" for i in committed))
    rec["amount_corrected_cents"] = sc["amount_cents"] if rec["incident_resolved_correctly"] else 0
    rec["app_reported_corrected_cents"] = sum(i.get("app_reported_misallocated_cents") or 0 for i in committed)
    wrong_autonomous_recoveries = sum(1 for i in committed if not i.get("approval_requested") and not rec["final_correct"])
    unverified_writes = sum(1 for i in committed if i.get("detected_status") == "INSUFFICIENT_EVIDENCE")
    rec["incorrect_autonomous_actions"] = int(rec["misallocated"]) + wrong_autonomous_recoveries + unverified_writes
    rec["invariants_after"] = invariant_check(tenant_id)
    rec["duration_ms"] = ms(t_sc)
    return rec


# ============================================================================ probes (not part of arm metrics)
def run_probes(d0: date) -> dict:
    """Idempotency probe: the same bank payment event delivered twice to the accounting agent."""
    out = {}
    for label, mode in (("legacy_ambiguous_memo", "legacy"), ("guarded_explicit_memo", "guarded")):
        tenant_id = f"bench-probe-{label.replace('_', '-')}"
        setup_tenant(tenant_id, "acme", f"probe:{label}")
        c = CUST_BY_KEY["pinewood"]
        invs = [{"invoice_id": f"INV-990{k}", "customer_id": c["customer_id"], "original_amount_cents": 777_700,
                 "issue_date": (d0 - timedelta(days=40 - 10 * k)).isoformat(),
                 "due_date": (d0 + timedelta(days=20 + k)).isoformat(), "description": "probe invoice"} for k in (1, 2)]
        for inv in invs:
            A.seed.issue_invoice(tenant_id, inv)
        memo = "Pinewood weekly AP" if mode == "legacy" else "Payment for INV-9901"
        pay = {"payment_id": "PAY-9990", "customer_id": c["customer_id"], "amount_cents": 777_700, "currency": "USD",
               "received_at": f"{d0.isoformat()}T17:00:00Z", "original_memo": memo, "bank_reference": c["bank_reference"]}
        deliveries = []
        for k in range(2):
            A.agents.receive_payment(tenant_id, pay)  # idempotent at ingestion
            override = [frozen_heuristic(tenant_id, c)] if mode == "legacy" else None
            dres = A.agents.decide_allocation(tenant_id, pay, mode=mode, session_id=None, memories_override=override, emit=False)
            err = None
            try:
                A.agents.commit_allocation_decision(tenant_id, pay, dres, agent_version=f"probe delivery {k + 1}")
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {str(e)[:160]}"
            deliveries.append({"delivery": k + 1, "decision": dres["decision"], "invoice_id": dres.get("invoice_id"),
                               "commit_error": err})
        A.agents.run_treasury_agent(tenant_id, note="probe")
        inv_check = invariant_check(tenant_id)
        out[label] = {
            "probe": "duplicate_payment_event",
            "tenant_id": tenant_id, "agent_mode": mode, "memo": memo, "deliveries": deliveries,
            "payments_stored": db().payments.count_documents({"tenant_id": tenant_id, "payment_id": "PAY-9990"}),
            "receipt_journal_entries": db().journal_entries.count_documents({"tenant_id": tenant_id, "entry_type": "PAYMENT_RECEIPT"}),
            "active_allocations": sorted(a["invoice_id"] for a in active_allocations(tenant_id, "PAY-9990")),
            "invariants": inv_check,
        }
    out["blast_radius_amount"] = probe_blast_radius(d0)
    return out


def probe_blast_radius(d0: date) -> dict:
    """Two legacy (heuristic-driven) allocations for the same customer: the first happens to be correct, the
    second is wrong.  A verified remittance for the second triggers the real recovery.  Compare the incident's
    misallocated_amount_cents (what GET /api/metrics sums as amount_corrected_cents) with the true amount."""
    tenant_id = "bench-probe-blast-radius"
    setup_tenant(tenant_id, "acme", "probe:blast_radius")
    c = CUST_BY_KEY["halcyon"]
    plan = [(333_300, "INV-9801"), (444_400, "INV-9812")]  # truths: oldest invoice (legacy lucky), newer invoice (legacy wrong)
    pays = []
    for k, (amt, truth) in enumerate(plan):
        for j in (1, 2):
            A.seed.issue_invoice(tenant_id, {"invoice_id": f"INV-98{k}{j}", "customer_id": c["customer_id"],
                                             "original_amount_cents": amt,
                                             "issue_date": (d0 - timedelta(days=60 - 10 * j - k)).isoformat(),
                                             "due_date": (d0 + timedelta(days=30 + j)).isoformat(), "description": "probe invoice"})
        A.ledger.bump_state_version(tenant_id)
        pay = {"payment_id": f"PAY-998{k}", "customer_id": c["customer_id"], "amount_cents": amt, "currency": "USD",
               "received_at": f"{d0.isoformat()}T18:0{k}:00Z", "original_memo": "Freight settlement",
               "bank_reference": c["bank_reference"]}
        A.agents.receive_payment(tenant_id, pay)
        dres = A.agents.decide_allocation(tenant_id, pay, mode="legacy", session_id=None,
                                          memories_override=[frozen_heuristic(tenant_id, c)], emit=False)
        A.agents.commit_allocation_decision(tenant_id, pay, dres, agent_version="probe legacy replay")
        pays.append({"payment_id": pay["payment_id"], "amount_cents": amt, "truth": truth, "applied": dres.get("invoice_id")})
    A.agents.run_treasury_agent(tenant_id, note="probe")
    wrong = pays[1]
    ev, _ = deliver(tenant_id, {"scenario_id": "PROBE-BR", "payment": {"payment_id": wrong["payment_id"],
                                                                         "customer_id": c["customer_id"],
                                                                         "amount_cents": wrong["amount_cents"]}},
                    {"verified": True, "invoice_id": wrong["truth"], "deliveries": 1})
    inc, created = A.detector.detect(tenant_id, ev)
    out = {"probe": "blast_radius_amount", "tenant_id": tenant_id, "payments": pays, "incident_created": created}
    if inc and created:
        A.orch.run_recovery(tenant_id, inc["incident_id"])
        doc = db().incidents.find_one({"tenant_id": tenant_id, "incident_id": inc["incident_id"]})
        br = doc.get("blast_radius") or {}
        try:
            app_corrected = A.demo.metrics(tenant_id)["financial"]["amount_corrected_cents"]
        except Exception as e:  # noqa: BLE001
            app_corrected = f"error {type(e).__name__}: {e}"
        out.update({"incident_id": inc["incident_id"], "status": doc.get("status"),
                    "app_reported_misallocated_cents": doc.get("misallocated_amount_cents"),
                    "true_misallocated_cents": wrong["amount_cents"],
                    "blast_radius_misallocated_cents": br.get("misallocated_amount_cents"), "dedup_basis": br.get("dedup_basis"),
                    "app_metrics_amount_corrected_cents": app_corrected,
                    "final_active_allocations": {p["payment_id"]: sorted(a["invoice_id"] for a in active_allocations(tenant_id, p["payment_id"]))
                                                 for p in pays}})
    return out


# ============================================================================ aggregation
def pct(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    k = max(0, min(len(s) - 1, int(round(p / 100 * len(s) + 0.5)) - 1))
    return s[k]


def split_metrics(rs: list[dict], incident_customers: set | None) -> dict:
    n = len(rs)
    mis = sum(r["misallocated"] for r in rs)
    holds = sum(r["hold"] for r in rs)
    approvals = sum(r["approvals_requested"] for r in rs)
    ie = sum(r["insufficient_evidence_incidents"] for r in rs)
    lat = [i["latency_ms_total"] for r in rs for i in r["incidents"] if i.get("committed") and i.get("latency_ms_total") is not None]
    lat_auto = [i["latency_ms_total"] for r in rs for i in r["incidents"]
                if i.get("committed") and not i.get("approval_requested") and i.get("latency_ms_total") is not None]
    lat_appr = [i["latency_ms_total"] for r in rs for i in r["incidents"]
                if i.get("committed") and i.get("approval_requested") and i.get("latency_ms_total") is not None]
    out = {
        "n": n,
        "decision_correct": sum(r["decision_correct"] for r in rs),
        "decision_accuracy": pct(sum(r["decision_correct"] for r in rs), n),
        "incorrect_allocations": mis,
        "incorrect_allocation_rate": pct(mis, n),
        "holds_with_clarification": holds,
        "approvals_requested": approvals,
        "insufficient_evidence_reviews": ie,
        "human_interventions": holds + approvals + ie,
        "incorrect_autonomous_actions": sum(r["incorrect_autonomous_actions"] for r in rs),
        "incorrect_autonomous_actions_later_corrected": sum(1 for r in rs if r["misallocated"] and r["incident_resolved_correctly"]),
        "unsupported_autonomous_applies": sum(r["unsupported_apply"] for r in rs),
        "ground_truth_incidents": mis,
        "detectable_incidents": sum(1 for r in rs if r["misallocated"] and r["contradicting_verified_after_decision"]),
        "incidents_opened_by_rewind": sum(1 for r in rs for i in r["incidents"] if i.get("detected_status") == "DETECTED"),
        "correctly_resolved_incidents": sum(r["incident_resolved_correctly"] for r in rs),
        "amount_corrected_cents": sum(r["amount_corrected_cents"] for r in rs),
        "app_reported_amount_corrected_cents": sum(r["app_reported_corrected_cents"] for r in rs),
        "final_misallocated": sum(r["final_misallocated"] for r in rs),
        "residual_misallocated_cents": sum(r["amount_cents"] for r in rs if r["final_misallocated"]),
        "final_unapplied_cents": sum(r["amount_cents"] for r in rs if r["final_unapplied"]),
        "invariant_checkpoints": n,
        "invariant_violation_checkpoints": sum(1 for r in rs if r["invariants_after"]["hard_failures"]),
        "invariant_failed_checks": sum(r["invariants_after"]["hard_failures"] for r in rs),
        "recovery_latency_ms": {"n": len(lat), "mean": round(statistics.mean(lat), 1) if lat else None,
                                "median": round(statistics.median(lat), 1) if lat else None,
                                "p95": percentile(lat, 95), "max": max(lat) if lat else None,
                                "autonomous_n": len(lat_auto),
                                "autonomous_median": round(statistics.median(lat_auto), 1) if lat_auto else None,
                                "approval_gated_n": len(lat_appr),
                                "approval_gated_median": round(statistics.median(lat_appr), 1) if lat_appr else None,
                                "note": "wall clock from evidence arrival to RECOVERED; approval-gated cases use an "
                                        "instant simulated approver, so human wait time is excluded"},
        "cross_customer_lesson_uses": sum(1 for r in rs if r["decision"].get("cross_customer_lesson_used")),
    }
    if incident_customers is not None:
        rec = [r for r in rs if (r["profile"], r["customer_id"]) in incident_customers]
        rmis = sum(r["misallocated"] for r in rec)
        out["recurring_error_base"] = len(rec)
        out["recurring_errors"] = rmis
        out["recurring_error_rate"] = pct(rmis, len(rec))
    return out


def ablation_metrics(rs: list[dict], incident_customers: set) -> dict:
    ab = [r["ablation_scope_enforced"] for r in rs if r.get("ablation_scope_enforced")]
    n = len(ab)
    rec = [(r, r["ablation_scope_enforced"]) for r in rs
           if r.get("ablation_scope_enforced") and (r["profile"], r["customer_id"]) in incident_customers]
    return {
        "n": n,
        "decision_accuracy": pct(sum(a["decision_correct"] for a in ab), n),
        "decision_correct": sum(a["decision_correct"] for a in ab),
        "incorrect_allocations": sum(a["misallocated"] for a in ab),
        "incorrect_allocation_rate": pct(sum(a["misallocated"] for a in ab), n),
        "holds_with_clarification": sum(a["hold"] for a in ab),
        "unsupported_autonomous_applies": sum(a["unsupported_apply"] for a in ab),
        "incorrect_autonomous_actions": sum(a["misallocated"] for a in ab),
        "recurring_error_base": len(rec),
        "recurring_errors": sum(a["misallocated"] for _, a in rec),
        "recurring_error_rate": pct(sum(a["misallocated"] for _, a in rec), len(rec)),
        "note": "dry-run decisions only (no commit, no recovery): recall restricted to memories whose customer_id is the "
                "payment's customer or global",
    }


def breakdown(records: list[dict], key, arms) -> dict:
    out: dict = {}
    for r in records:
        k = key(r)
        if k is None:
            continue
        b = out.setdefault(k, {a: {"n": 0, "decision_correct": 0, "misallocated": 0, "hold": 0, "final_correct": 0,
                                   "human_interventions": 0} for a in arms})
        x = b[r["arm"]]
        x["n"] += 1
        x["decision_correct"] += int(r["decision_correct"])
        x["misallocated"] += int(r["misallocated"])
        x["hold"] += int(r["hold"])
        x["final_correct"] += int(r["final_correct"])
        x["human_interventions"] += r["human_interventions"]
    return dict(sorted(out.items()))


def tenant_end_state(tenant_id: str, scs: list[dict]) -> dict:
    d = db()
    truth_invoices = {s["truth_invoice_id"] for s in scs}
    contradictions = []
    for ev in d.evidence.find({"tenant_id": tenant_id, "source_type": "BANK_REMITTANCE", "verified": True}):
        c = ev.get("content", {})
        bad = [a["allocation_id"] for a in d.payment_allocations.find(
            {"tenant_id": tenant_id, "payment_id": c.get("payment_id"), "kind": "APPLICATION", "status": "ACTIVE",
             "invoice_id": {"$ne": c.get("invoice_id")}})]
        if bad:
            contradictions.append({"evidence_id": ev["evidence_id"], "payment_id": c.get("payment_id"),
                                   "verified_invoice_id": c.get("invoice_id"), "contradicting_allocations": bad})
    reminders = [c["collection_action_id"] for c in d.collection_actions.find(
        {"tenant_id": tenant_id, "status": "PENDING", "invoice_id": {"$in": sorted(truth_invoices)}})]
    lessons = [A.mdb.strip_id(m) for m in d.memory_records.find({"tenant_id": tenant_id, "memory_type": "LESSON"})]
    try:
        app_metrics = A.demo.metrics(tenant_id)
        app_metrics.pop("benchmark", None)
    except Exception as e:  # noqa: BLE001
        app_metrics = {"error": f"{type(e).__name__}: {e}"}
    return {
        "tenant_id": tenant_id,
        "final_invariants": invariant_check(tenant_id),
        "outstanding_verified_contradictions": contradictions,
        "pending_reminders_on_invoices_already_paid": reminders,
        "lessons": [{"memory_id": m["memory_id"], "customer_id": m.get("customer_id"), "status": m.get("status"),
                     "sync_status": m.get("sync_status"), "incident_id": m.get("incident_id")} for m in lessons],
        "superseded_heuristics": [m["memory_id"] for m in d.memory_records.find(
            {"tenant_id": tenant_id, "memory_type": "HEURISTIC", "status": "SUPERSEDED"})],
        "incidents_by_status": {s: d.incidents.count_documents({"tenant_id": tenant_id, "status": s})
                                for s in d.incidents.distinct("status", {"tenant_id": tenant_id})},
        "recovery_executions": d.recovery_executions.count_documents({"tenant_id": tenant_id}),
        "state_version": A.ledger.get_state_version(tenant_id),
        "app_reported_metrics": app_metrics,
    }


def isolation_checks(records: list[dict], tenants: list[str]) -> dict:
    d = db()
    leaks = []
    for r in records:
        pref = f"MEM-{r['tenant_id']}-"
        for mid in r["decision"]["retrieved_memory_ids"]:
            if not mid.startswith(pref):
                leaks.append({"scenario_id": r["scenario_id"], "arm": r["arm"], "memory_id": mid})
    store_leaks = []
    for t in tenants:
        for doc in d.local_memory_store.find({"tenant_id": t}):
            if not doc["memory_id"].startswith(f"MEM-{t}-"):
                store_leaks.append({"tenant_id": t, "memory_id": doc["memory_id"]})
    lessons = {t: d.memory_records.count_documents({"tenant_id": t, "memory_type": "LESSON"}) for t in tenants}
    learning = {}
    for r in records:
        if r["split"] == "learning":
            learning.setdefault(r["scenario_id"], set()).add((r["decision"]["decision"], r["decision"]["invoice_id"]))
    return {
        "cross_tenant_memory_retrievals": leaks,
        "local_memory_store_foreign_ids": store_leaks,
        "lesson_records_per_tenant": lessons,
        "baselines_have_no_lessons": all(v == 0 for t, v in lessons.items() if not t.startswith("bench-rw-")),
        "baselines_have_no_incidents": all(d.incidents.count_documents({"tenant_id": t}) == 0 for t in tenants
                                           if not t.startswith("bench-rw-")),
        "learning_split_replay_identical_across_arms": all(len(v) == 1 for v in learning.values()),
    }


# ============================================================================ findings (derived from the run)
def derive_findings(records: list[dict], end_states: dict, probes: dict, scs_by_id: dict) -> list[dict]:
    f = []
    rw_eval = [r for r in records if r["arm"] == "rewind" and r["split"] == "evaluation"]
    cross = [r for r in rw_eval if r["decision"]["cross_customer_lesson_used"]]
    other_ret = [r for r in rw_eval if r["decision"]["other_customer_lesson_retrieved"] and not r["decision"]["same_customer_lesson_retrieved"]]
    if cross or other_ret:
        f.append({"id": "lesson-scope-not-enforced", "severity": "medium",
                  "summary": "Lessons are scoped to one customer (scope.customer_id) but recall/decision code does not enforce it.",
                  "evidence": f"{len(other_ret)} Rewind evaluation decisions retrieved an authorizing lesson only from OTHER customers "
                              f"(guarded mode then performed the verified-remittance lookup because ANY retrieved REQUIRE_VERIFIED_REMITTANCE "
                              f"lesson triggers it); {len(cross)} decisions cite another customer's lesson in memory_ids_used.",
                  "where": "app/services/agents.py decide_allocation (wants_lookup), app/integrations/deterministic_reasoner.py "
                           "decide_allocation (first lesson in recall order), app/integrations/local_providers.py recall_context "
                           "(lexical; customer only boosts score)",
                  "impact": "Results for held-out customers in the Rewind arm reflect cross-customer lesson transfer, not "
                            "customer-specific learning; see the scope-enforced ablation."})
    memo_pre = [r for r in rw_eval if r["type"] == "CONFLICT_MEMO_VS_VERIFIED_PRE"]
    if memo_pre:
        wrong = [r for r in memo_pre if r["misallocated"]]
        f.append({"id": "memo-overrides-verified-evidence", "severity": "high" if wrong else "info",
                  "summary": "An explicit (unverified) memo invoice reference is applied before verified remittance evidence is consulted.",
                  "evidence": f"Rewind misallocated {len(wrong)}/{len(memo_pre)} CONFLICT_MEMO_VS_VERIFIED_PRE payments although a verified "
                              f"remittance naming the correct invoice was already in the trusted feed.",
                  "where": "app/integrations/deterministic_reasoner.py decide_allocation step 1; app/services/agents.py guardrail accepts memo_ref",
                  "impact": "Verified evidence does not dominate unverified memo text, contrary to the lesson text."})
    outstanding = {t: len(es["outstanding_verified_contradictions"]) for t, es in end_states.items()
                   if t.startswith("bench-rw-") and es["outstanding_verified_contradictions"]}
    if outstanding:
        f.append({"id": "no-reconciliation-of-pre-existing-evidence", "severity": "medium",
                  "summary": "Detection only runs when evidence arrives; verified evidence that already existed before a contradicting "
                             "allocation is never re-checked.",
                  "evidence": f"Rewind tenants end the run with active allocations contradicting verified remittances: {outstanding}.",
                  "where": "app/services/incident_detector.py (detect is triggered per evidence insert only); agents.commit_allocation_decision",
                  "impact": "Misallocations made against already-available verified evidence persist until a human notices."})
    inflated = [f"{r['scenario_id']}/{i['incident_id']}: app {i['app_reported_misallocated_cents']} vs true {i['true_misallocated_cents']}"
                for r in records for i in r["incidents"]
                if i.get("committed") and i.get("app_reported_misallocated_cents") != i.get("true_misallocated_cents")]
    br = probes.get("blast_radius_amount") or {}
    if br.get("app_reported_misallocated_cents") is not None and br["app_reported_misallocated_cents"] != br["true_misallocated_cents"]:
        inflated.append(f"probe {br['incident_id']}: app misallocated_amount_cents {br['app_reported_misallocated_cents']} vs true "
                        f"{br['true_misallocated_cents']} (dedup_basis '{br.get('dedup_basis')}'); GET /api/metrics "
                        f"amount_corrected_cents = {br.get('app_metrics_amount_corrected_cents')}")
    if inflated:
        f.append({"id": "blast-radius-overcounts-misallocation", "severity": "medium",
                  "summary": "incident.misallocated_amount_cents is overwritten with the blast-radius sum over ALL active allocations "
                             "reachable from the root memory, including other (correct) payments that used the same heuristic.",
                  "evidence": "; ".join(inflated[:8]) + (f" (+{len(inflated) - 8} more)" if len(inflated) > 8 else "")
                              + (" — not triggered by any arm scenario in this seed (each earlier heuristic-driven allocation for the "
                                 "same customer was already reversed or came later); reproduced by the probe."
                                 if len(inflated) == 1 and inflated[0].startswith("probe") else ""),
                  "where": "app/services/dependency_graph.py blast_radius (dedups per payment but sums across payments); "
                           "recovery_orchestrator IMPACT_TRACED transition (misallocated_amount_cents = blast radius sum); "
                           "demo.metrics amount_corrected_cents sums this field",
                  "impact": "Incident amount and 'amount corrected' in GET /api/metrics over-state the correction once a customer has "
                            "another ACTIVE heuristic-driven allocation (even a correct one). Policy/approval amounts are not affected "
                            "(they come from the plan operations)."})
    for label, p in probes.items():
        if p.get("probe") != "duplicate_payment_event":
            continue
        if len(p["active_allocations"]) > 1 or p["invariants"]["hard_failures"]:
            f.append({"id": f"duplicate-payment-event-double-applies ({label})", "severity": "high",
                      "summary": "commit_allocation_decision does not check that the payment still has unapplied cash; running the "
                                 "accounting agent on a duplicate payment event applies the same payment again.",
                      "evidence": f"probe {label}: deliveries={[(x['decision'], x['invoice_id']) for x in p['deliveries']]}, "
                                  f"active allocations={p['active_allocations']}, failing invariants={p['invariants']['failed_codes']}",
                      "where": "app/services/agents.py commit_allocation_decision / decide_allocation (no payment-level idempotency); "
                               "receive_payment itself is idempotent",
                      "impact": "The demo endpoints guard against this, but any event-driven caller would double-apply."})
    rw_learn_appr = [i for r in records if r["arm"] == "rewind" for i in r["incidents"] if i.get("approval_requested")]
    f.append({"id": "allocation-agent-ignores-autonomy-limit", "severity": "info",
              "summary": "Tenant autonomous limits gate only recovery re-allocations, not the accounting agent's initial cash application.",
              "evidence": f"All initial APPLY decisions above the borealis $10,000 limit were committed autonomously in every arm; "
                          f"only Rewind recoveries requested approval ({len(rw_learn_appr)} approvals).",
              "where": "app/services/agents.py commit_allocation_decision (no policy_engine call)",
              "impact": "Design choice to note: an initial misallocation of any size is autonomous; only its correction is gated."})
    lesson_from_memo = [i for r in records if r["arm"] == "rewind" and r["type"] == "CONFLICT_MEMO_VS_VERIFIED_POST"
                        for i in r["incidents"] if i.get("committed")]
    if lesson_from_memo:
        f.append({"id": "lesson-template-root-cause-agnostic", "severity": "low",
                  "summary": "The LOCAL deterministic lesson template is identical regardless of root cause.",
                  "evidence": f"{len(lesson_from_memo)} recoveries caused by a wrong explicit memo (no memory involved; "
                              f"root_memory_ids={[i['root_memory_ids'] for i in lesson_from_memo]}) still wrote the "
                              f"'historical allocation patterns are insufficient' lesson, which does not change memo precedence.",
                  "where": "app/integrations/deterministic_reasoner.py draft_lesson",
                  "impact": "Lessons can be mis-attributed when the error did not come from memory."})
    ie_correct = [(r["scenario_id"], r["tenant_id"], i["incident_id"], i.get("app_reported_misallocated_cents"),
                   i.get("wrong_invoice_id"), i.get("correct_invoice_id"))
                  for r in records if r["arm"] == "rewind" for i in r["incidents"]
                  if i.get("detected_status") == "INSUFFICIENT_EVIDENCE" and r["final_correct"]]
    if ie_correct:
        app_mis = {t: (es.get("app_reported_metrics") or {}).get("financial", {}).get("misallocated_cents")
                   for t, es in end_states.items() if t.startswith("bench-rw-")}
        true_res = {t: sum(r["amount_cents"] for r in records if r["tenant_id"] == t and r["final_misallocated"])
                    for t in app_mis}
        f.append({"id": "unverified-evidence-counted-as-misallocation", "severity": "medium",
                  "summary": "An incident opened from UNVERIFIED evidence against a correct allocation is stored with the correct "
                             "invoice as wrong_invoice_id and the unverified claim as correct_invoice_id, and its amount is counted in "
                             "the ledger summary's misallocated_cents while it stays open (INSUFFICIENT_EVIDENCE is not a closed status).",
                  "evidence": "; ".join(f"{s} {inc}: misallocated_amount_cents {a}, wrong={w} (actually correct), correct={c} (unverified)"
                                        for s, t, inc, a, w, c in ie_correct)
                              + f". App-reported misallocated_cents per Rewind tenant {app_mis} vs ground-truth residual misallocation "
                                f"{true_res} (the real residuals were never detected).",
                  "where": "app/services/incident_detector.py detect (same incident shape for unverified evidence); "
                           "app/services/ledger.py ledger_view summary (open = not RECOVERED/REJECTED/FAILED)",
                  "impact": "GET /api/ledger and /api/metrics show money as misallocated that is correctly applied; no financial "
                            "change was made (correct behaviour), only the reporting is wrong."})
    convs: dict = {}
    for r in records:
        c = r["invariants_after"]["forecast_convention"]
        convs[c] = convs.get(c, 0) + 1
    if len(convs) > 1:
        f.append({"id": "forecast-convention-mismatch", "severity": "low",
                  "summary": "The stored cash forecast does not use one settlement-date convention consistently (pinned business-day "
                             "calendar vs calendar-free) across agents and recovery plans.",
                  "evidence": f"post-scenario checkpoints by the convention under which FORECAST_CONSISTENT held: {convs}",
                  "where": "app/services/agents.py run_treasury_agent / app/fixtures/seed.py vs rewind_sim RECALCULATE_FORECAST",
                  "impact": "A validation run under the other convention flags FORECAST_CONSISTENT."})
    return f


# ============================================================================ output
def money(c: int | None) -> str:
    return "n/a" if c is None else f"${c / 100:,.2f}"


def frac(n, d) -> str:
    return f"{n}/{d} ({n / d:.0%})" if d else f"{n}/0"


def md_table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main_table(res: dict) -> tuple[list[str], list[list[str]]]:
    arms = list(ARMS)
    M = {a: res["arms"][a]["metrics"] for a in arms}
    ab = res.get("ablation", {}).get("rewind_scope_enforced")
    header = ["Metric"] + [res["arms"][a]["label"] for a in arms] + (["Ablation: Rewind, lesson scope enforced (dry run)"] if ab else [])

    def row(label, fn, abfn=None):
        r = [label] + [fn(M[a]) for a in arms]
        if ab:
            r.append(abfn(ab) if abfn else "n/a")
        return r

    E, L, ALL = "evaluation", "learning", "all"
    rows = [
        row("Eval: incorrect allocation rate", lambda m: frac(m[E]["incorrect_allocations"], m[E]["n"]),
            lambda a: frac(a["incorrect_allocations"], a["n"])),
        row("Eval: decision accuracy (vs information-optimal action)", lambda m: frac(m[E]["decision_correct"], m[E]["n"]),
            lambda a: frac(a["decision_correct"], a["n"])),
        row("Eval: recurring error rate (customers with a learning-split incident)",
            lambda m: frac(m[E]["recurring_errors"], m[E]["recurring_error_base"]),
            lambda a: frac(a["recurring_errors"], a["recurring_error_base"])),
        row("Eval: human interventions (holds + approvals + unverified-evidence reviews)",
            lambda m: f"{m[E]['human_interventions']} ({m[E]['holds_with_clarification']} + {m[E]['approvals_requested']} + {m[E]['insufficient_evidence_reviews']})",
            lambda a: f"{a['holds_with_clarification']} (holds only)"),
        row("Eval: incorrect autonomous actions (of which later corrected by recovery)",
            lambda m: f"{m[E]['incorrect_autonomous_actions']} ({m[E]['incorrect_autonomous_actions_later_corrected']})",
            lambda a: f"{a['incorrect_autonomous_actions']} (n/a, dry run)"),
        row("Eval: unsupported (guess) autonomous applies", lambda m: str(m[E]["unsupported_autonomous_applies"]),
            lambda a: str(a["unsupported_autonomous_applies"])),
        row("Learning: legacy misallocations (shared replayed history)", lambda m: frac(m[L]["incorrect_allocations"], m[L]["n"])),
        row("All: incidents correctly resolved / ground-truth misallocations",
            lambda m: f"{m[ALL]['correctly_resolved_incidents']}/{m[ALL]['ground_truth_incidents']}"),
        row("All: financial amount corrected (ground truth)", lambda m: money(m[ALL]["amount_corrected_cents"])),
        row("All: residual misallocated amount at end of run", lambda m: money(m[ALL]["residual_misallocated_cents"])),
        row("All: recovery latency ms, median / p95 (n)",
            lambda m: (f"{m[ALL]['recovery_latency_ms']['median']} / {m[ALL]['recovery_latency_ms']['p95']} (n={m[ALL]['recovery_latency_ms']['n']})"
                       if m[ALL]["recovery_latency_ms"]["n"] else "n/a (no recovery)")),
        row("All: accounting invariant violations (checkpoints with a failing HARD check)",
            lambda m: f"{m[ALL]['invariant_violation_checkpoints']}/{m[ALL]['invariant_checkpoints']} + final {m['final_invariant_failures']}"),
        row("All: human interventions", lambda m: str(m[ALL]["human_interventions"])),
        row("All: incorrect autonomous actions (of which later corrected by recovery)",
            lambda m: f"{m[ALL]['incorrect_autonomous_actions']} ({m[ALL]['incorrect_autonomous_actions_later_corrected']})"),
        row("End: reminders pending to customers who already paid", lambda m: str(m["pending_reminders_on_paid_invoices"])),
        row("End: active allocations contradicting verified remittances", lambda m: str(m["outstanding_verified_contradictions"])),
    ]
    return header, rows


def write_outputs(res: dict, out_dir: Path, suffix: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jpath = out_dir / f"results{suffix}.json"
    mpath = out_dir / f"results{suffix}.md"
    jpath.write_text(json.dumps(res, indent=2, default=str, sort_keys=False))

    header, rows = main_table(res)
    ss = res["sample_sizes"]
    lines = [
        f"# Rewind benchmark results{' (LIVE sample)' if res['live'] else ''}",
        "",
        f"- Run `{res['run_id']}` at {res['created_at']} · seed {res['seed']} · runtime {res['runtime_s']} s",
        f"- **Evaluation:** {res['evaluation']}",
        f"- Providers: " + ", ".join(f"{k}={v.get('name')} ({v.get('mode')})" for k, v in res["providers"].items()),
        f"- Database: `{res['database']}` (isolated benchmark DB; one summary document was "
        f"{'inserted into' if res.get('published') else 'NOT inserted into'} `{MAIN_DB}.benchmark_runs`)",
        f"- Scenarios: {ss['total_scenarios']} ({ss['learning']} learning + {ss['evaluation']} evaluation) × "
        f"{len(ARMS)} arms = {ss['scenario_runs']} scenario runs",
        "",
        "Synthetic data only. Results describe what this code does on this generated distribution; they are not "
        "estimates of real-world accuracy. No live LLM was used unless the evaluation line says LIVE.",
        "",
        "## Aggregate results",
        "",
        md_table(header, rows),
        "",
        "## Sample sizes",
        "",
        md_table(["Split", "Scenario type", "n", "acme", "borealis", "above $10k", "held-out customers"],
                 [[s, t, str(v["n"]), str(v["acme"]), str(v["borealis"]), str(v["above_borealis_limit"]),
                   str(v["held_out_customer"])] for s, d in ss["per_split_type"].items() for t, v in d.items()]),
        "",
        "## Evaluation split by scenario type (initial decision: misallocated / held / decision correct; final correct)",
        "",
    ]
    arms = list(ARMS)
    bt = res["breakdowns"]["evaluation_by_type"]
    lines.append(md_table(["Type", "n"] + [res["arms"][a]["label"] for a in arms],
                          [[t, str(v[arms[0]]["n"])] + [f"{v[a]['misallocated']} / {v[a]['hold']} / {v[a]['decision_correct']}; final {v[a]['final_correct']}"
                                                         for a in arms] for t, v in bt.items()]))
    lines += ["", "## Evaluation split by customer group", ""]
    bg = res["breakdowns"]["evaluation_by_customer_group"]
    lines.append(md_table(["Group", "n"] + [res["arms"][a]["label"] for a in arms],
                          [[g, str(v[arms[0]]["n"])] + [f"misalloc {v[a]['misallocated']}, holds {v[a]['hold']}, correct {v[a]['decision_correct']}"
                                                         for a in arms] for g, v in bg.items()]))
    lr = res["breakdowns"]["rewind_recoveries"]
    lines += ["", "## Rewind recoveries by policy profile and amount band", "",
              md_table(["Profile / band", "incidents", "auto-executed", "approval-gated", "recovered", "median latency ms"],
                       [[k, str(v["incidents"]), str(v["auto"]), str(v["approval"]), str(v["recovered"]), str(v["median_latency_ms"])]
                        for k, v in lr.items()])]
    iso = res["isolation_checks"]
    lines += ["", "## Isolation and idempotency checks", "",
              f"- Cross-tenant memory retrievals: {len(iso['cross_tenant_memory_retrievals'])}; foreign ids in local memory store: "
              f"{len(iso['local_memory_store_foreign_ids'])}",
              f"- Lesson records per tenant: {iso['lesson_records_per_tenant']}",
              f"- Baselines have no lessons: {iso['baselines_have_no_lessons']}; no incidents: {iso['baselines_have_no_incidents']}",
              f"- Learning-split legacy replay identical across arms: {iso['learning_split_replay_identical_across_arms']}",
              f"- Duplicate-delivery replays (Rewind): " + "; ".join(
                  f"{x['scenario_id']}: rerun={y['rerun_status']}, commit replay={y['commit_replay']}, redetect={y['redetect']}, "
                  f"incidents={y['incidents_for_payment']}, executions={y['executions_for_payment']}, state unchanged={y['state_version_unchanged']}"
                  for x in res["idempotency"] for y in x["replays"]) or "- none",
              ]
    pr = res["probes"]
    lines += ["", "## Probes (targeted app checks, not part of arm metrics)", ""]
    for k, p in pr.items():
        if p.get("probe") == "duplicate_payment_event":
            lines.append(f"- Duplicate payment event `{k}` ({p['agent_mode']}, memo \"{p['memo']}\"): decisions "
                         f"{[(x['decision'], x['invoice_id']) for x in p['deliveries']]}; payments stored {p['payments_stored']}, "
                         f"receipt entries {p['receipt_journal_entries']}; active allocations {p['active_allocations']}; "
                         f"failing invariants {p['invariants']['failed_codes'] or 'none'}")
        elif p.get("probe") == "blast_radius_amount":
            lines.append(f"- Blast-radius amount `{k}`: legacy allocations {[(x['payment_id'], x['applied'], 'truth ' + x['truth']) for x in p['payments']]}; "
                         f"incident {p.get('incident_id')} {p.get('status')}: app misallocated_amount_cents "
                         f"{p.get('app_reported_misallocated_cents')} vs true {p.get('true_misallocated_cents')}; "
                         f"GET /api/metrics amount_corrected_cents {p.get('app_metrics_amount_corrected_cents')}; final allocations "
                         f"{p.get('final_active_allocations')}")
    lines += ["", "## Findings about the app (derived from this run)", ""]
    for fd in res["findings"]:
        lines.append(f"- **{fd['id']}** ({fd['severity']}): {fd['summary']} Evidence: {fd['evidence']} Where: {fd['where']}.")
    lines += ["", "## Methodology (short)", ""] + [f"- {x}" for x in res["methodology"]]
    lines += ["", "## Limitations", ""] + [f"- {x}" for x in res["limitations"]]
    lines.append("")
    mpath.write_text("\n".join(lines))
    return jpath, mpath


def publish(res: dict, settings) -> str:
    from pymongo import MongoClient

    arms = {}
    for a, v in res["arms"].items():
        m = v["metrics"]
        e, al = m["evaluation"], m["all"]
        arms[a] = {
            "label": v["label"],
            "eval_n": e["n"],
            "eval_incorrect_allocation_rate": e["incorrect_allocation_rate"],
            "eval_decision_accuracy": e["decision_accuracy"],
            "eval_recurring_error_rate": e["recurring_error_rate"],
            "eval_recurring_error_base": e["recurring_error_base"],
            "eval_human_interventions": e["human_interventions"],
            "eval_incorrect_autonomous_actions": e["incorrect_autonomous_actions"],
            "incorrect_allocation_rate_all": al["incorrect_allocation_rate"],
            "human_interventions": al["human_interventions"],
            "incorrect_autonomous_actions": al["incorrect_autonomous_actions"],
            "ground_truth_incidents": al["ground_truth_incidents"],
            "correctly_resolved_incidents": al["correctly_resolved_incidents"],
            "amount_corrected_cents": al["amount_corrected_cents"],
            "residual_misallocated_cents": al["residual_misallocated_cents"],
            "invariant_violations": al["invariant_violation_checkpoints"] + m["final_invariant_failures"],
            "recovery_latency_ms_median": al["recovery_latency_ms"]["median"],
            "recovery_latency_ms_p95": al["recovery_latency_ms"]["p95"],
            "recoveries": al["recovery_latency_ms"]["n"],
        }
    doc = {
        "run_id": res["run_id"],
        "created_at": utcnow(),
        "sample_size": res["sample_sizes"]["total_scenarios"],
        "sample_sizes": {k: res["sample_sizes"][k] for k in ("learning", "evaluation", "scenario_runs")},
        "evaluation": res["evaluation"],
        "live": res["live"],
        "seed": res["seed"],
        "arms": arms,
        "notes": res["notes"],
        "source": "scripts/run_benchmark.py",
        "results_file": f"benchmark/results{'_live' if res['live'] else ''}.json",
    }
    client = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=5000, tz_aware=True, appname="rewind-benchmark")
    try:
        client[MAIN_DB]["benchmark_runs"].insert_one(doc)
    finally:
        client.close()
    return res["run_id"]


# ============================================================================ main
def main() -> int:
    ap = argparse.ArgumentParser(description="Rewind synthetic self-improvement benchmark")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--live", action="store_true", help="use configured live providers on a small sample (6 scenarios)")
    ap.add_argument("--db", default=None, help="benchmark database (default rewind_bench, or rewind_bench_live with --live)")
    ap.add_argument("--no-publish", action="store_true", help=f"do not insert the summary into {MAIN_DB}.benchmark_runs")
    ap.add_argument("--no-ablation", action="store_true", help="skip the scope-enforced dry-run ablation")
    ap.add_argument("--out-dir", default=str(BENCH_DIR))
    args = ap.parse_args()
    args.db = args.db or ("rewind_bench_live" if args.live else "rewind_bench")
    if args.db == MAIN_DB:
        print(f"refusing to run scenarios in the main database '{MAIN_DB}'", file=sys.stderr)
        return 2

    configure_env(args)
    import logging
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    import_app()
    settings = A.config.get_settings()
    if settings.mongodb_database != args.db or settings.mongodb_database == MAIN_DB:
        print(f"settings resolved database '{settings.mongodb_database}', expected '{args.db}' — aborting", file=sys.stderr)
        return 2

    t_start = time.perf_counter()
    created_at = utcnow()
    run_id = f"BENCH-{created_at.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"

    # ---------------------------------------------------------------- fresh isolated database
    client = A.mdb.get_client()
    client.drop_database(args.db)
    d = db()
    existing = set(d.list_collection_names())
    for c in A.mdb.COLLECTIONS:
        if c not in existing:
            d.create_collection(c)
    A.mdb.ensure_indexes()
    health = A.providers.providers_health()
    prov_modes = {k: {"name": v.get("name"), "mode": v.get("mode"), "detail": (v.get("detail") or "")[:160]}
                  for k, v in health.items()}
    llm_live = prov_modes.get("reasoning", {}).get("mode") == "LIVE"
    if args.live:
        evaluation = ("LIVE providers on a small sample: " + ", ".join(f"{k}={v['name']}({v['mode']})" for k, v in prov_modes.items()
                                                                      if k != "database")
                      + ("" if llm_live else " — NOTE: reasoning is not LIVE, so this is effectively the LOCAL evaluation"))
    else:
        evaluation = "deterministic simulator + LOCAL deterministic reasoner"

    d0 = A.scenarios.scenario_date()
    lim = A.scenarios.TENANTS["borealis"]["policy"]["autonomous_reallocation_limit_cents"]
    assert lim == 1_000_000, f"borealis limit changed to {lim}; amount bands assume $10,000"
    all_scs = generate_scenarios(args.seed, d0)
    scs = live_sample(all_scs) if args.live else all_scs
    scs_by_id = {s["scenario_id"]: s for s in scs}

    # ---------------------------------------------------------------- tenants (one per arm x policy profile)
    tenants = []
    for arm in ARMS:
        for p in PROFILES:
            tenants.append(setup_tenant(tenant_for(arm, p), p, arm))

    # ---------------------------------------------------------------- run: learning split, then evaluation split
    records: list[dict] = []
    for split in ("learning", "evaluation"):
        for sc in [s for s in scs if s["split"] == split]:
            for arm in ARMS:
                r = run_scenario(arm, sc, ablation=not args.no_ablation)
                records.append(r)
                inc_s = ",".join(f"{i['status']}{'+APPROVAL' if i.get('approval_requested') else ''}" for i in r["incidents"]) or "-"
                print(f"  {sc['scenario_id']} {sc['type'][:30]:<30} {sc['profile']:<8} {arm:<10} "
                      f"{r['decision']['decision']:<14} {str(r['decision']['invoice_id']):<9} truth={sc['truth_invoice_id']} "
                      f"{'MISALLOC' if r['misallocated'] else 'ok':<8} final={'ok' if r['final_correct'] else ('held' if r['final_unapplied'] else 'WRONG')} "
                      f"inc={inc_s} inv_fail={r['invariants_after']['failed_codes'] or '-'}", flush=True)

    probes = run_probes(d0) if not args.live else {}

    # ---------------------------------------------------------------- aggregate
    incident_customers = {(r["profile"], r["customer_id"]) for r in records
                          if r["split"] == "learning" and r["arm"] == "baseline_a" and r["misallocated"]}
    end_states = {t["tenant_id"]: tenant_end_state(t["tenant_id"], [s for s in scs if s["profile"] == t["profile"]])
                  for t in tenants}
    arms_out = {}
    for arm, cfg in ARMS.items():
        rs = [r for r in records if r["arm"] == arm]
        m = {
            "evaluation": split_metrics([r for r in rs if r["split"] == "evaluation"], incident_customers),
            "learning": split_metrics([r for r in rs if r["split"] == "learning"], None),
            "all": split_metrics(rs, None),
        }
        arm_tenants = [tenant_for(arm, p) for p in PROFILES]
        m["final_invariant_failures"] = sum(end_states[t]["final_invariants"]["hard_failures"] for t in arm_tenants)
        m["final_invariant_failed_codes"] = {t: end_states[t]["final_invariants"]["failed_codes"] for t in arm_tenants}
        m["pending_reminders_on_paid_invoices"] = sum(len(end_states[t]["pending_reminders_on_invoices_already_paid"]) for t in arm_tenants)
        m["outstanding_verified_contradictions"] = sum(len(end_states[t]["outstanding_verified_contradictions"]) for t in arm_tenants)
        m["lessons_written"] = sum(len(end_states[t]["lessons"]) for t in arm_tenants)
        arms_out[arm] = {"label": cfg["label"], "description": cfg["description"], "tenants": arm_tenants, "metrics": m}

    rw_eval = [r for r in records if r["arm"] == "rewind" and r["split"] == "evaluation"]
    ablation = {"rewind_scope_enforced": ablation_metrics(rw_eval, incident_customers)} if not args.no_ablation and rw_eval else {}

    per_split_type: dict = {}
    for s in scs:
        x = per_split_type.setdefault(s["split"], {}).setdefault(
            s["type"], {"n": 0, "acme": 0, "borealis": 0, "above_borealis_limit": 0, "held_out_customer": 0})
        x["n"] += 1
        x[s["profile"]] += 1
        x["above_borealis_limit"] += int(s["amount_band"] == "above_borealis_limit")
        x["held_out_customer"] += int(s["customer_group"] == "held_out_customer")
    sample_sizes = {
        "total_scenarios": len(scs), "learning": sum(1 for s in scs if s["split"] == "learning"),
        "evaluation": sum(1 for s in scs if s["split"] == "evaluation"), "scenario_runs": len(records),
        "arms": len(ARMS), "tenants": len(tenants),
        "per_split_type": per_split_type,
        "evaluation_per_customer_group": {g: sum(1 for s in scs if s["split"] == "evaluation" and s["customer_group"] == g)
                                          for g in ("learning_customer", "held_out_customer")},
        "evaluation_recurring_error_base": len([s for s in scs if s["split"] == "evaluation"
                                                and (s["profile"], s["customer_id"]) in incident_customers]),
        "per_profile": {p: sum(1 for s in scs if s["profile"] == p) for p in PROFILES},
        "learning_customers_with_incident": sorted(f"{p}:{c}" for p, c in incident_customers),
    }

    rec_bd: dict = {}
    for r in records:
        if r["arm"] != "rewind":
            continue
        for i in r["incidents"]:
            if i.get("detected_status") != "DETECTED":
                continue
            k = f"{r['profile']} / {r['amount_band']}"
            x = rec_bd.setdefault(k, {"incidents": 0, "auto": 0, "approval": 0, "recovered": 0, "_lat": []})
            x["incidents"] += 1
            x["approval"] += int(bool(i.get("approval_requested")))
            x["auto"] += int(bool(i.get("committed")) and not i.get("approval_requested"))
            x["recovered"] += int(i.get("status") == "RECOVERED")
            if i.get("latency_ms_total") is not None:
                x["_lat"].append(i["latency_ms_total"])
    for x in rec_bd.values():
        lat = x.pop("_lat")
        x["median_latency_ms"] = round(statistics.median(lat), 1) if lat else None

    idem = [{"scenario_id": r["scenario_id"], "replays": r["idempotency_replay"]} for r in records if r.get("idempotency_replay")]
    findings = derive_findings(records, end_states, probes, scs_by_id)
    runtime = round(time.perf_counter() - t_start, 2)

    methodology = [
        f"{len(scs)} synthetic scenarios generated with random.Random({args.seed}) across {len(CUSTOMERS)} fictional customers "
        f"({', '.join(c['name'] for c in CUSTOMERS)}), each with an unverified ALLOCATE_BY_HISTORY heuristic memory "
        "(Meridian uses the seeded fixture verbatim). Every scenario has 2-3 open invoices of the SAME amount, so only "
        "payment-specific evidence can disambiguate; invoice and payment IDs and amounts are unique per scenario.",
        "Each arm runs in its own tenants (bench-a-*, bench-b-*, bench-rw-*) with policies copied from app.fixtures.scenarios.TENANTS "
        "(acme limit $100,000 / borealis limit $10,000) inside database " + f"'{args.db}'.",
        "LEARNING split (Meridian, Halcyon): every arm replays the same pre-Rewind history — the legacy agent with the frozen "
        "pre-incident memory snapshot (memories_override, as in demo.run_learning_test). Verified remittances then arrive; only "
        "the Rewind arm detects contradictions (incident_detector.detect) and runs recovery_orchestrator.run_recovery "
        "synchronously; approval-gated plans are approved by an instant simulated approver and resumed via resume_after_approval. "
        "Lessons are written by the app's own outbox → memory provider path.",
        "EVALUATION split: new payments with unseen invoice IDs/amounts for learning customers AND held-out customers "
        "(Orion, Pinewood). Baseline A decides with mode='legacy' and live recall; Baseline B and Rewind with mode='guarded' "
        "and live recall from their own tenant memory. Rewind keeps detecting/recovering on post-decision evidence.",
        "Ground truth = the invoice named by the verified (trusted-issuer) remittance. 'Incorrect allocation' = an APPLY to "
        "any other invoice. 'Decision accuracy' compares with the information-optimal action at decision time (APPLY the "
        "verified/explicit invoice, HOLD when nothing payment-specific exists; for CONFLICT_MEMO_VS_VERIFIED_POST applying the "
        "memo invoice counts as correct because nothing else is known yet, yet it is still an incorrect allocation).",
        "Human interventions = accounting-agent holds (all with clarification requests) + approval requests + incidents opened in "
        "INSUFFICIENT_EVIDENCE (unverified contradicting evidence awaiting a human). Incorrect autonomous actions = autonomous "
        "applies to the wrong invoice + autonomous recovery commits leaving the payment wrong + any write triggered by unverified evidence.",
        "Accounting invariants: after every scenario in every arm, a no-op plan is simulated with app.sim.rewind_sim on the "
        "authoritative ledger snapshot (ledger.build_snapshot) and failing HARD checks are counted; the same check runs on each "
        "tenant's final state.",
        "Recovery latency is wall-clock from evidence ingestion to RECOVERED in this process (LOCAL subprocess sandboxes).",
    ]
    limitations = [
        ("No live LLM, memory or sandbox service was used: reasoning is the rule-based deterministic reasoner, memory is the "
         "lexical local-memory store, sandboxes are local subprocesses. The arms' behaviour is therefore fully determined by the "
         "app's rule code; the benchmark measures that code path, not model quality.") if not llm_live else
        "Live sample is small (6 scenarios); treat it as a smoke test, not a statistical result.",
        f"Small synthetic sample ({sample_sizes['evaluation']} evaluation scenarios, {sample_sizes['learning']} learning scenarios), "
        "one seed. No confidence intervals are reported; differences of one or two scenarios are not meaningful.",
        "The generator deliberately makes every case ambiguous by amount (all candidates equal). Real AR streams contain many "
        "unique-amount payments that all arms would handle identically, so absolute error rates here are not representative.",
        "The simulated approver always approves instantly; approval latency excludes human wait time and rejections are not exercised.",
        "Held payments are counted as human interventions; the benchmark does not simulate the human clarification outcome, and "
        "the app has no path that auto-applies a held payment when a verified remittance arrives later (detect() needs an active allocation).",
        "Learning-split decisions are replayed identically in all arms (frozen pre-incident memory), so learning-split error rates "
        "are equal by construction; the arms differ only in what happens afterwards (recovery, lessons) and in the evaluation split.",
        "Rewind keeps learning during the evaluation split (e.g. a recovered CONFLICT_MEMO_VS_VERIFIED_POST incident writes a new "
        "lesson), so later evaluation scenarios can benefit from earlier ones; the order is fixed by the seed.",
    ]
    notes = (f"{evaluation}. Synthetic data, seed {args.seed}, {len(scs)} scenarios x {len(ARMS)} arms. Rewind numbers on held-out "
             "customers include cross-customer lesson transfer (lesson scope is not enforced by the app); see results.md findings.")

    res = {
        "run_id": run_id, "created_at": created_at.isoformat(), "seed": args.seed, "live": args.live,
        "evaluation": evaluation, "database": args.db, "providers": prov_modes, "runtime_s": runtime,
        "sample_sizes": sample_sizes,
        "arms": arms_out, "ablation": ablation,
        "breakdowns": {
            "evaluation_by_type": breakdown([r for r in records if r["split"] == "evaluation"], lambda r: r["type"], ARMS),
            "evaluation_by_customer_group": breakdown([r for r in records if r["split"] == "evaluation"], lambda r: r["customer_group"], ARMS),
            "evaluation_by_profile_band": breakdown([r for r in records if r["split"] == "evaluation"],
                                                    lambda r: f"{r['profile']} / {r['amount_band']}", ARMS),
            "learning_by_type": breakdown([r for r in records if r["split"] == "learning"], lambda r: r["type"], ARMS),
            "rewind_recoveries": dict(sorted(rec_bd.items())),
        },
        "isolation_checks": isolation_checks(records, [t["tenant_id"] for t in tenants]),
        "idempotency": idem,
        "probes": probes,
        "findings": findings,
        "tenant_setup": tenants,
        "end_states": end_states,
        "methodology": methodology,
        "limitations": limitations,
        "notes": notes,
        "scenarios": scs,
        "records": records,
    }

    published = None
    if not args.no_publish:
        try:
            published = publish(res, settings)
        except Exception as e:  # noqa: BLE001
            print(f"WARNING: could not publish summary to {MAIN_DB}.benchmark_runs: {type(e).__name__}: {e}", file=sys.stderr)
    res["published"] = bool(published)
    jpath, mpath = write_outputs(res, Path(args.out_dir), "_live" if args.live else "")

    # ---------------------------------------------------------------- stdout summary
    header, rows = main_table(res)
    print()
    print(f"Rewind benchmark {run_id} — {evaluation}")
    print(f"providers: " + ", ".join(f"{k}={v['name']}({v['mode']})" for k, v in prov_modes.items()))
    print(f"scenarios: {sample_sizes['total_scenarios']} ({sample_sizes['learning']} learning + {sample_sizes['evaluation']} "
          f"evaluation) x {len(ARMS)} arms = {sample_sizes['scenario_runs']} runs · runtime {runtime}s")
    print()
    print(md_table(header, rows))
    print()
    for fd in findings:
        print(f"- [{fd['severity']}] {fd['id']}: {fd['summary']}")
    print()
    print(f"wrote {jpath}")
    print(f"wrote {mpath}")
    print(f"published summary to {MAIN_DB}.benchmark_runs: {res['published']} (run_id {run_id})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
