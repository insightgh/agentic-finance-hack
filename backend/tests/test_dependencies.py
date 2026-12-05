"""Dependency graph: provenance edges, blast radius de-duplication, cycle safety, tenant isolation."""
from __future__ import annotations

import threading

import pytest

from app.integrations.mongodb_adapter import utcnow
from app.services import dependency_graph

pytestmark = pytest.mark.usefixtures("fresh_tenants")

USD60K = 6_000_000
HEUR = "MEM-acme-meridian-heuristic"


def _key(e):
    return (e["from_node_id"], e["to_node_id"], e["relationship_type"])


def _edge(tenant, src, dst, rel="TEST_LINK", src_type="test", dst_type="test"):
    return {"tenant_id": tenant, "from_node_id": src, "from_type": src_type, "to_node_id": dst, "to_type": dst_type,
            "relationship_type": rel, "incident_id": None, "created_at": utcnow()}


def _within(seconds, fn, *args, **kw):
    """Run fn in a worker thread; fail (instead of hanging the suite) if it does not terminate."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn(*args, **kw)
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), f"{getattr(fn, '__name__', fn)} did not terminate within {seconds}s (cycle?)"
    if "error" in box:
        raise box["error"]
    return box["value"]


def _actions(db, tenant):
    return {a["agent_id"]: a for a in db.agent_actions.find({"tenant_id": tenant}).sort("created_at", 1)}


# ------------------------------------------------------------------------------------------- provenance edges
def test_root_memory_connects_to_incorrect_accounting_action(flow, db):
    out = flow.create_incident("acme")
    act_id = out["accounting_action"]
    act = db.agent_actions.find_one({"tenant_id": "acme", "action_id": act_id})
    assert act["agent_id"] == "accounting-agent" and act["action_type"] == "ALLOCATE_PAYMENT"
    assert act["memory_ids"] == [HEUR] and act["invoice_id"] == "INV-1042"
    assert act["output_entity_ids"] == ["ALLOC-PAY-9001-01", "JE-PAY-9001-APP-01"]
    edge = db.dependencies.find_one({"tenant_id": "acme", "from_node_id": HEUR, "relationship_type": "MEMORY_INFLUENCED_ACTION"})
    assert edge is not None and edge["to_node_id"] == act_id and edge["to_type"] == "agent_action"

    edges, method = dependency_graph.graph_lookup("acme", [HEUR])
    assert method == "$graphLookup"
    keys = {_key(e) for e in edges}
    assert (HEUR, act_id, "MEMORY_INFLUENCED_ACTION") in keys
    assert (act_id, "ALLOC-PAY-9001-01", "ACTION_CREATED_ALLOCATION") in keys
    assert ("ALLOC-PAY-9001-01", "JE-PAY-9001-APP-01", "ALLOCATION_POSTED_ENTRY") in keys
    assert ("ALLOC-PAY-9001-01", "INV-1042", "ALLOCATION_AFFECTED_INVOICE") in keys

    # the recovery investigation attributes the incident to that memory
    ev, _ = flow.deliver_remittance("acme")
    from app.services import incident_detector, recovery_orchestrator
    inc, _ = incident_detector.detect("acme", ev)
    assert inc["original_action_id"] == act_id and inc["wrong_allocation_id"] == "ALLOC-PAY-9001-01"
    recovery_orchestrator.run_recovery("acme", inc["incident_id"])
    inc = flow.incident("acme", inc["incident_id"])
    assert inc["root_memory_ids"] == [HEUR]
    assert HEUR in inc["investigation"]["suspected_memory_ids"]
    assert db.dependencies.find_one({"tenant_id": "acme", "from_node_id": inc["incident_id"], "to_node_id": HEUR,
                                     "relationship_type": "INCIDENT_ROOT_MEMORY"})


def test_affected_invoice_connects_to_collections_and_forecast_actions(flow, db):
    flow.create_incident("acme")
    acts = _actions(db, "acme")
    acct, coll, treas = acts["accounting-agent"], acts["collections-agent"], acts["treasury-agent"]
    col = db.collection_actions.find_one({"tenant_id": "acme", "invoice_id": "INV-1047"})
    fc = db.cash_forecasts.find_one({"tenant_id": "acme", "status": "CURRENT"})
    assert col["status"] == "PENDING" and fc["generated_by"] == "treasury-agent"
    keys = {_key(e) for e in db.dependencies.find({"tenant_id": "acme"})}
    assert (acct["action_id"], "INV-1047", "DECISION_LEFT_INVOICE_OPEN") in keys
    assert ("INV-1047", coll["action_id"], "INVOICE_TRIGGERED_COLLECTION") in keys
    assert (coll["action_id"], col["collection_action_id"], "ACTION_CREATED_REMINDER") in keys
    assert ("INV-1047", treas["action_id"], "INVOICE_INFLUENCED_FORECAST") in keys
    assert (treas["action_id"], fc["forecast_id"], "ACTION_CREATED_FORECAST") in keys

    edges, _ = dependency_graph.graph_lookup("acme", [HEUR])
    paths = dependency_graph.paths_from([HEUR], edges)
    assert paths[col["collection_action_id"]] == [HEUR, acct["action_id"], "INV-1047", coll["action_id"], col["collection_action_id"]]
    fc_path = paths[fc["forecast_id"]]
    assert fc_path[0] == HEUR and fc_path[-2:] == [treas["action_id"], fc["forecast_id"]]
    assert any(n.startswith("INV-") for n in fc_path)

    br = dependency_graph.blast_radius("acme", [HEUR], "PAY-9001", "INV-1042", "INV-1047")
    by_id = {a["node_id"]: a for a in br["affected"]}
    assert by_id["INV-1047"]["impact_class"] == "INCORRECT_STATUS"
    assert by_id[col["collection_action_id"]]["impact_class"] == "PENDING_ACTION"
    assert by_id[fc["forecast_id"]]["impact_class"] == "INCORRECT_FORECAST"
    assert by_id[coll["action_id"]]["type"] == by_id[treas["action_id"]]["type"] == "agent_action"


# ------------------------------------------------------------------------------------------- blast radius
def test_blast_radius_counts_misallocated_money_once(flow, db):
    flow.create_incident("acme")
    br = dependency_graph.blast_radius("acme", [HEUR], "PAY-9001", "INV-1042", "INV-1047")
    assert br["misallocated_amount_cents"] == USD60K
    assert br["naive_sum_cents"] == 3 * USD60K == 18_000_000
    assert br["potential_exposure_cents"] == USD60K and br["realized_loss_cents"] == 0
    assert br["dedup_basis"] == "PAY-9001" and br["traversal_method"] == "$graphLookup"
    ids = [a["node_id"] for a in br["affected"]]
    assert len(ids) == len(set(ids)) and HEUR not in ids
    money = {a["impact_class"]: a["amount_cents"] for a in br["affected"] if a["amount_cents"]}
    assert money == {"MISALLOCATED_AMOUNT": USD60K, "PENDING_ACTION": USD60K, "INCORRECT_FORECAST": USD60K}

    # extra (redundant) paths to the same allocation never double count it
    db.dependencies.insert_many([_edge("acme", HEUR, "ALLOC-PAY-9001-01", "TEST_SHORTCUT", "memory", "allocation"),
                                 _edge("acme", "INV-1042", "ALLOC-PAY-9001-01", "TEST_BACKREF", "invoice", "allocation")])
    br2 = dependency_graph.blast_radius("acme", [HEUR], "PAY-9001", "INV-1042", "INV-1047")
    assert br2["misallocated_amount_cents"] == USD60K and br2["naive_sum_cents"] == 18_000_000
    assert [a["node_id"] for a in br2["affected"]].count("ALLOC-PAY-9001-01") == 1


def test_incident_blast_radius_recorded_by_recovery(flow):
    inc = flow.run("acme")
    br = inc["blast_radius"]
    assert br["misallocated_amount_cents"] == USD60K and br["naive_sum_cents"] == 18_000_000
    assert br["root_node_ids"] == [HEUR] and inc["misallocated_amount_cents"] == USD60K
    assert {"ALLOC-PAY-9001-01", "INV-1042", "INV-1047", "JE-PAY-9001-APP-01"} <= set(inc["affected_entity_ids"])


# ------------------------------------------------------------------------------------------- traversal safety
def test_traversal_handles_cycles(db):
    cyc = [("CYC-A", "CYC-B"), ("CYC-B", "CYC-C"), ("CYC-C", "CYC-A"), ("CYC-B", "CYC-B"), ("CYC-C", "CYC-D")]
    db.dependencies.insert_many([_edge("acme", a, b) for a, b in cyc])
    expected = {(a, b, "TEST_LINK") for a, b in cyc}

    edges, method = _within(10, dependency_graph.graph_lookup, "acme", ["CYC-A"])
    assert method == "$graphLookup"
    assert len(edges) == len(expected) and {_key(e) for e in edges} == expected

    bfs = _within(10, dependency_graph.bfs_edges, "acme", ["CYC-A"])
    assert len(bfs) == len(expected) and {_key(e) for e in bfs} == expected

    # pure in-memory traversal through the test hook, with a cycle back to the root
    adj = {}
    for a, b in cyc:
        adj.setdefault(a, []).append({"from_node_id": a, "from_type": "test", "to_node_id": b, "to_type": "test",
                                      "relationship_type": "TEST_LINK"})
    mem = _within(10, dependency_graph.bfs_edges, "acme", ["CYC-A"], edge_source=lambda n: adj.get(n, []))
    assert {_key(e) for e in mem} == expected and len(mem) == len(expected)

    paths = _within(10, dependency_graph.paths_from, ["CYC-A"], edges)
    assert paths["CYC-D"] == ["CYC-A", "CYC-B", "CYC-C", "CYC-D"]
    br = _within(10, dependency_graph.blast_radius, "acme", ["CYC-A"], "PAY-X", "INV-X", "INV-Y")
    ids = [a["node_id"] for a in br["affected"]]
    assert sorted(ids) == ["CYC-B", "CYC-C", "CYC-D"]


def test_traversal_never_crosses_tenants(flow, db):
    flow.create_incident("acme")
    flow.create_incident("borealis")
    acme_act = db.agent_actions.find_one({"tenant_id": "acme", "agent_id": "accounting-agent"})["action_id"]
    bor_actions = {a["action_id"] for a in db.agent_actions.find({"tenant_id": "borealis"})}
    acme_actions = {a["action_id"] for a in db.agent_actions.find({"tenant_id": "acme"})}
    # borealis-owned edges that hang off node ids which also exist (or are referenced) in acme's graph
    db.dependencies.insert_many([
        _edge("borealis", "INV-1047", "LEAK-1", "INVOICE_TRIGGERED_COLLECTION", "invoice", "collection_action"),
        _edge("borealis", acme_act, "LEAK-2", "ACTION_CREATED_ALLOCATION", "agent_action", "allocation"),
        _edge("borealis", HEUR, "LEAK-3", "MEMORY_INFLUENCED_ACTION", "memory", "agent_action"),
        _edge("borealis", "LEAK-3", "LEAK-4"),
    ])
    acme_keys = {_key(e) for e in db.dependencies.find({"tenant_id": "acme"})}

    def assert_acme_only(edges):
        nodes = {e["from_node_id"] for e in edges} | {e["to_node_id"] for e in edges}
        assert not any(n.startswith("LEAK-") for n in nodes)
        assert not (nodes & bor_actions)
        assert {_key(e) for e in edges} <= acme_keys

    edges, method = dependency_graph.graph_lookup("acme", [HEUR])
    assert method == "$graphLookup" and edges
    assert_acme_only(edges)
    assert_acme_only(dependency_graph.bfs_edges("acme", [HEUR]))
    br = dependency_graph.blast_radius("acme", [HEUR], "PAY-9001", "INV-1042", "INV-1047")
    assert not any(a["node_id"].startswith("LEAK-") or a["node_id"] in bor_actions for a in br["affected"])
    view = dependency_graph.graph_view("acme")
    view_ids = {n["id"] for n in view["nodes"]}
    assert not any(i.startswith("LEAK-") for i in view_ids) and not (view_ids & bor_actions)

    # and the other direction: borealis traversal never reaches acme's actions
    b_edges, _ = dependency_graph.graph_lookup("borealis", ["MEM-borealis-meridian-heuristic"])
    b_nodes = {e["from_node_id"] for e in b_edges} | {e["to_node_id"] for e in b_edges}
    assert b_edges and not (b_nodes & acme_actions)
