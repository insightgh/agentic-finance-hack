"""Financial dependency graph: blast-radius tracing over MongoDB `dependencies` edges.

Primary traversal uses MongoDB `$graphLookup` (tenant-restricted, depth-bounded, cycle-safe).
A deterministic BFS with an explicit visited set is used as a fallback and for path recovery.
"""
from __future__ import annotations

from collections import deque

from pymongo.errors import PyMongoError

from app.integrations.mongodb_adapter import get_db, strip_id

REPAIR_RELATIONSHIPS = {"INCIDENT_RESOLVED_BY", "RECOVERY_POSTED_ENTRY", "RECOVERY_CREATED_ALLOCATION",
                        "RECOVERY_CANCELED_ACTION", "RECOVERY_RECALCULATED_FORECAST", "LESSON_SUPERSEDES",
                        "INCIDENT_PRODUCED_LESSON", "EVIDENCE_TRIGGERED_INCIDENT", "INCIDENT_ROOT_MEMORY"}


def graph_lookup(tenant_id: str, root_ids: list[str], max_depth: int = 8, exclude_repairs: bool = True) -> tuple[list[dict], str]:
    """Return all edges reachable downstream from root_ids. (edges, method)."""
    db = get_db()
    restrict: dict = {"tenant_id": tenant_id}
    if exclude_repairs:
        restrict["relationship_type"] = {"$nin": sorted(REPAIR_RELATIONSHIPS)}
    try:
        pipeline = [
            {"$match": {**restrict, "from_node_id": {"$in": root_ids}}},
            {"$graphLookup": {
                "from": "dependencies", "startWith": "$to_node_id", "connectFromField": "to_node_id",
                "connectToField": "from_node_id", "as": "downstream", "maxDepth": max_depth, "depthField": "depth",
                "restrictSearchWithMatch": restrict,
            }},
        ]
        edges: dict = {}
        for doc in db.dependencies.aggregate(pipeline):
            for e in [doc] + doc.get("downstream", []):
                key = (e["from_node_id"], e["to_node_id"], e["relationship_type"])
                edges[key] = {k: e[k] for k in ("from_node_id", "from_type", "to_node_id", "to_type", "relationship_type")}
        return list(edges.values()), "$graphLookup"
    except PyMongoError:
        return bfs_edges(tenant_id, root_ids, max_depth, exclude_repairs), "bfs"


def bfs_edges(tenant_id: str, root_ids: list[str], max_depth: int = 8, exclude_repairs: bool = True,
              edge_source=None) -> list[dict]:
    """Deterministic BFS with cycle detection. edge_source(node_id) -> outgoing edges (for tests)."""
    db = get_db() if edge_source is None else None

    def out_edges(n):
        if edge_source is not None:
            return edge_source(n)
        q = {"tenant_id": tenant_id, "from_node_id": n}
        return list(db.dependencies.find(q))

    seen_nodes = set(root_ids)
    seen_edges: dict = {}
    frontier = deque((r, 0) for r in sorted(root_ids))
    while frontier:
        node, depth = frontier.popleft()
        if depth > max_depth:
            continue
        for e in sorted(out_edges(node), key=lambda x: (x["to_node_id"], x["relationship_type"])):
            if exclude_repairs and e["relationship_type"] in REPAIR_RELATIONSHIPS:
                continue
            key = (e["from_node_id"], e["to_node_id"], e["relationship_type"])
            if key not in seen_edges:
                seen_edges[key] = {k: e.get(k) for k in ("from_node_id", "from_type", "to_node_id", "to_type", "relationship_type")}
            if e["to_node_id"] not in seen_nodes:
                seen_nodes.add(e["to_node_id"])
                frontier.append((e["to_node_id"], depth + 1))
    return list(seen_edges.values())


def paths_from(root_ids: list[str], edges: list[dict]) -> dict[str, list[str]]:
    """Shortest dependency path from any root to each reachable node (cycle-safe BFS)."""
    adj: dict[str, list[str]] = {}
    for e in edges:
        adj.setdefault(e["from_node_id"], []).append(e["to_node_id"])
    paths = {r: [r] for r in root_ids}
    q = deque(sorted(root_ids))
    while q:
        n = q.popleft()
        for m in sorted(adj.get(n, [])):
            if m not in paths:
                paths[m] = paths[n] + [m]
                q.append(m)
    return paths


def blast_radius(tenant_id: str, root_ids: list[str], payment_id: str, wrong_invoice_id: str,
                 correct_invoice_id: str, forecast_impact: dict | None = None) -> dict:
    """Classify affected entities without double counting the same underlying money."""
    db = get_db()
    edges, method = graph_lookup(tenant_id, root_ids)
    paths = paths_from(root_ids, edges)
    types = {e["to_node_id"]: e["to_type"] for e in edges}
    types.update({e["from_node_id"]: e["from_type"] for e in edges})
    affected = []
    misallocated = 0
    seen_payments: set = set()
    naive = 0
    potential = 0
    for node_id in sorted(paths, key=lambda n: (len(paths[n]), n)):
        if node_id in root_ids:
            continue
        t = types.get(node_id, "unknown")
        item = {"node_id": node_id, "type": t, "path": paths[node_id], "amount_cents": 0}
        if t == "allocation":
            a = db.payment_allocations.find_one({"tenant_id": tenant_id, "allocation_id": node_id}) or {}
            if a.get("status") != "ACTIVE":
                continue
            amt = a.get("amount_cents", 0)
            item.update(impact_class="MISALLOCATED_AMOUNT", amount_cents=amt,
                        label=f"{node_id}: {a.get('payment_id')} → {a.get('invoice_id')} (should be {correct_invoice_id})")
            naive += amt
            if a.get("payment_id") not in seen_payments:
                seen_payments.add(a.get("payment_id"))
                misallocated += amt
        elif t == "journal_entry":
            j = db.journal_entries.find_one({"tenant_id": tenant_id, "journal_entry_id": node_id}) or {}
            item.update(impact_class="ACCOUNTING_ENTRY", label=f"{node_id} ({j.get('entry_type')}) posted against the wrong invoice")
        elif t == "invoice":
            inv = db.invoices.find_one({"tenant_id": tenant_id, "invoice_id": node_id}) or {}
            wrong = "incorrectly marked PAID" if node_id == wrong_invoice_id else "incorrectly still outstanding/overdue"
            item.update(impact_class="INCORRECT_STATUS", label=f"{node_id} {wrong} (status {inv.get('status')})")
        elif t == "collection_action":
            c = db.collection_actions.find_one({"tenant_id": tenant_id, "collection_action_id": node_id}) or {}
            if c.get("status") == "PENDING":
                amt = c.get("amount_cents", 0)
                naive += amt
                potential = max(potential, amt)
                item.update(impact_class="PENDING_ACTION", amount_cents=amt,
                            label=f"{node_id}: reminder for {c.get('invoice_id')} queued to a customer who already paid (not sent)")
            else:
                item.update(impact_class="PENDING_ACTION", label=f"{node_id} ({c.get('status')})")
        elif t == "forecast":
            f = db.cash_forecasts.find_one({"tenant_id": tenant_id, "forecast_id": node_id}) or {}
            if f.get("status") != "CURRENT":
                continue
            amt = f.get("total_expected_cents", 0)
            naive += amt
            item.update(impact_class="INCORRECT_FORECAST", amount_cents=amt,
                        label=f"{node_id}: expected receipts timed from incorrect invoice state")
        elif t == "agent_action":
            act = db.agent_actions.find_one({"tenant_id": tenant_id, "action_id": node_id}) or {}
            item.update(impact_class="AGENT_DECISION", label=f"{act.get('agent_id')}: {act.get('explanation', '')[:90]}")
        else:
            item.update(impact_class="OTHER", label=node_id)
        affected.append(item)
    return {
        "root_node_ids": root_ids,
        "affected": affected,
        "edges": edges,
        "misallocated_amount_cents": misallocated,
        "potential_exposure_cents": potential,
        "realized_loss_cents": 0,
        "forecast_impact": forecast_impact or {},
        "naive_sum_cents": naive,
        "dedup_basis": ", ".join(sorted(seen_payments)) or payment_id,
        "traversal_method": method,
        "max_depth": 8,
    }


# ------------------------------------------------------------------------- UI graph view
_TYPE_BY_PREFIX = [("MEM-", "memory"), ("ACT-", "agent_action"), ("ALLOC-", "allocation"), ("INV-", "invoice"),
                   ("PAY-", "payment"), ("JE-", "journal_entry"), ("COL-", "collection_action"), ("FC-", "forecast"),
                   ("EV-", "evidence"), ("INC-", "incident"), ("PLAN-", "recovery")]


def _node(db, tenant_id: str, node_id: str, ntype: str) -> dict:
    q = {"tenant_id": tenant_id}
    data: dict = {}
    label, subtitle = node_id, ntype
    if ntype == "memory" or ntype == "lesson":
        d = strip_id(db.memory_records.find_one({**q, "memory_id": node_id})) or {}
        data = d
        ntype = "lesson" if d.get("memory_type") == "LESSON" else "memory"
        label = {"HEURISTIC": "Customer heuristic", "LESSON": "Learned lesson", "PREFERENCE": "Preference"}.get(d.get("memory_type"), "Memory")
        subtitle = (d.get("content") or "")[:70]
    elif ntype == "agent_action":
        d = strip_id(db.agent_actions.find_one({**q, "action_id": node_id})) or {}
        data = d
        label = {"accounting-agent": "Accounting agent", "collections-agent": "Collections agent",
                 "treasury-agent": "Treasury agent"}.get(d.get("agent_id"), d.get("agent_id", "Agent"))
        subtitle = d.get("action_type", "")
    elif ntype == "allocation":
        d = strip_id(db.payment_allocations.find_one({**q, "allocation_id": node_id})) or {}
        data = d
        label = f"{'Reversal' if d.get('kind') == 'REVERSAL' else 'Allocation'} → {d.get('invoice_id')}"
        subtitle = f"${d.get('amount_cents', 0) / 100:,.0f} · {d.get('status')}"
    elif ntype == "invoice":
        d = strip_id(db.invoices.find_one({**q, "invoice_id": node_id})) or {}
        data = d
        label = node_id
        subtitle = f"{d.get('status')} · ${d.get('outstanding_amount_cents', 0) / 100:,.0f} outstanding"
    elif ntype == "payment":
        d = strip_id(db.payments.find_one({**q, "payment_id": node_id})) or {}
        data = d
        label = node_id
        subtitle = f"${d.get('amount_cents', 0) / 100:,.0f} · \"{d.get('original_memo', '')}\""
    elif ntype == "journal_entry":
        d = strip_id(db.journal_entries.find_one({**q, "journal_entry_id": node_id})) or {}
        data = d
        label = (d.get("entry_type") or "Journal entry").replace("_", " ").title()
        subtitle = node_id
    elif ntype == "collection_action":
        d = strip_id(db.collection_actions.find_one({**q, "collection_action_id": node_id})) or {}
        data = d
        label = f"Reminder → {d.get('invoice_id')}"
        subtitle = d.get("status", "")
    elif ntype == "forecast":
        d = strip_id(db.cash_forecasts.find_one({**q, "forecast_id": node_id})) or {}
        data = d
        label = f"Cash forecast v{d.get('version', '?')}"
        subtitle = f"weighted ${d.get('weighted_expected_cents', 0) / 100:,.0f} · {d.get('status', '')}"
    elif ntype == "evidence":
        d = strip_id(db.evidence.find_one({**q, "evidence_id": node_id})) or {}
        data = d
        label = "Verified remittance" if d.get("verified") else ("Payment memo" if d.get("source_type") == "PAYMENT_MEMO" else "Evidence")
        subtitle = (d.get("content") or {}).get("note") or (d.get("content") or {}).get("memo") or node_id
    elif ntype == "incident":
        d = strip_id(db.incidents.find_one({**q, "incident_id": node_id})) or {}
        data = {k: d.get(k) for k in ("incident_id", "status", "misallocated_amount_cents", "payment_id",
                                      "wrong_invoice_id", "correct_invoice_id", "policy_decision")}
        label = "Rewind incident"
        subtitle = f"{node_id} · {d.get('status')}"
    elif ntype == "recovery":
        d = strip_id(db.recovery_plans.find_one({**q, "plan_id": node_id})) or {}
        data = {k: d.get(k) for k in ("plan_id", "label", "strategy_name", "verdict", "status", "plan_hash", "sandbox_id")}
        label = f"Repair {d.get('label', '')}: {d.get('strategy_name', '')}"
        subtitle = d.get("status", "")
    return {"id": node_id, "type": ntype, "label": label, "subtitle": subtitle, "data": data}


def graph_view(tenant_id: str, incident_id: str | None = None) -> dict:
    db = get_db()
    deps = list(db.dependencies.find({"tenant_id": tenant_id}))
    incident = db.incidents.find_one({"tenant_id": tenant_id, "incident_id": incident_id}) if incident_id else \
        db.incidents.find_one({"tenant_id": tenant_id}, sort=[("created_at", -1)])
    if incident is not None:
        inc_id = incident["incident_id"]
        # show the original causal chain plus this incident's repair; hide other incidents' repair edges
        deps = [d for d in deps if d.get("incident_id") in (None, inc_id)]
    node_types: dict[str, str] = {}
    for d in deps:
        node_types.setdefault(d["from_node_id"], d.get("from_type") or "unknown")
        node_types.setdefault(d["to_node_id"], d.get("to_type") or "unknown")
    nodes = {nid: _node(db, tenant_id, nid, t) for nid, t in node_types.items()}

    affected_ids: set = set()
    repaired_ids: set = set()
    root_ids: list[str] = []
    status = incident["status"] if incident else None
    recovered = status in ("MEMORY_UPDATING", "RECOVERED", "MEMORY_SYNC_PENDING")
    if incident is not None:
        root_ids = list(incident.get("root_memory_ids", []))
        affected_ids = set(incident.get("affected_entity_ids", []))
        if recovered:
            repair_rels = REPAIR_RELATIONSHIPS - {"LESSON_SUPERSEDES", "INCIDENT_ROOT_MEMORY", "EVIDENCE_TRIGGERED_INCIDENT"}
            for d in deps:
                if d["relationship_type"] in repair_rels:
                    repaired_ids.add(d["to_node_id"])
    for nid, n in nodes.items():
        t = n["type"]
        d = n["data"] or {}
        st = "normal"
        if t == "evidence":
            st = "evidence"
        if nid in affected_ids:
            st = "affected"
        if t == "memory" and d.get("status") in ("SUPERSEDED", "INVALID"):
            st = "invalidated"
        elif t == "memory" and nid in root_ids:
            st = "invalidated" if incident and status not in ("DETECTED",) else "affected"
        if t == "lesson":
            st = "repaired" if d.get("sync_status") == "SYNCED" else "pending"
        if t == "incident":
            st = "repaired" if status == "RECOVERED" else ("pending" if status in ("AWAITING_APPROVAL", "MEMORY_SYNC_PENDING") else "affected")
        if t == "recovery":
            st = "repaired" if d.get("status") == "EXECUTED" else "pending"
        if recovered and (nid in repaired_ids or (nid in affected_ids and t in ("invoice", "collection_action"))):
            st = "repaired"
        if recovered and t == "allocation" and d.get("status") == "REVERSED":
            st = "invalidated"
        if recovered and t == "forecast" and d.get("status") == "SUPERSEDED" and nid in affected_ids:
            st = "invalidated"
        if t == "agent_action" and nid in affected_ids and recovered:
            st = "invalidated"
        n["status"] = st
    edges = []
    for i, d in enumerate(deps):
        src_st = nodes[d["from_node_id"]]["status"]
        dst_st = nodes[d["to_node_id"]]["status"]
        est = "repaired" if d["relationship_type"] in REPAIR_RELATIONSHIPS else \
            ("affected" if src_st in ("affected", "invalidated") and dst_st in ("affected", "invalidated", "repaired") else "normal")
        edges.append({"id": f"e{i}", "source": d["from_node_id"], "target": d["to_node_id"],
                      "relationship": d["relationship_type"], "status": est})
    return {"nodes": list(nodes.values()), "edges": edges, "root_ids": root_ids,
            "incident_id": incident["incident_id"] if incident else None,
            "traversal": {"method": "$graphLookup", "max_depth": 8, "visited": len(nodes)}}
