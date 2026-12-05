"""MongoDB (Atlas or self-hosted replica set) — the authoritative financial store."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.client_session import ClientSession
from pymongo.database import Database
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from app.config import get_settings

_client: MongoClient | None = None
_lock = threading.Lock()

COLLECTIONS = [
    "tenants", "customers", "invoices", "payments", "payment_allocations", "journal_entries",
    "memory_records", "evidence", "agent_actions", "dependencies", "incidents", "recovery_plans",
    "policies", "approvals", "workflow_events", "memory_outbox", "collection_actions",
    "cash_forecasts", "recovery_executions", "counters", "learning_runs", "benchmark_runs",
    "local_memory_store", "sandbox_runs", "market_context",
]

# Collections whose documents belong to a tenant and may be reset by the demo reset endpoint.
TENANT_SCOPED = [c for c in COLLECTIONS if c not in ("counters", "benchmark_runs", "market_context")]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).isoformat().replace("+00:00", "Z")


def get_client() -> MongoClient:
    global _client
    with _lock:
        if _client is None:
            s = get_settings()
            _client = MongoClient(s.mongodb_uri, serverSelectionTimeoutMS=5000, tz_aware=True, appname="rewind")
        return _client


def get_db() -> Database:
    return get_client()[get_settings().mongodb_database]


def run_transaction(fn: Callable[[ClientSession], Any]) -> Any:
    """Run fn inside a multi-document ACID transaction (retries transient errors)."""
    client = get_client()
    with client.start_session() as session:
        return session.with_transaction(
            fn,
            read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern("majority"),
        )


def next_seq(name: str, session: ClientSession | None = None) -> int:
    doc = get_db().counters.find_one_and_update(
        {"_id": name}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER, session=session
    )
    return int(doc["seq"])


def ensure_indexes() -> None:
    db = get_db()
    u = {"unique": True}
    db.tenants.create_index([("tenant_id", ASCENDING)], **u)
    db.market_context.create_index([("context_id", ASCENDING)], **u)
    db.market_context.create_index([("fetched_at", DESCENDING)])
    db.customers.create_index([("tenant_id", ASCENDING), ("customer_id", ASCENDING)], **u)
    db.invoices.create_index([("tenant_id", ASCENDING), ("invoice_id", ASCENDING)], **u)
    db.invoices.create_index([("tenant_id", ASCENDING), ("customer_id", ASCENDING), ("status", ASCENDING)])
    db.payments.create_index([("tenant_id", ASCENDING), ("payment_id", ASCENDING)], **u)
    db.payment_allocations.create_index([("tenant_id", ASCENDING), ("allocation_id", ASCENDING)], **u)
    db.payment_allocations.create_index([("tenant_id", ASCENDING), ("payment_id", ASCENDING), ("status", ASCENDING)])
    db.journal_entries.create_index([("tenant_id", ASCENDING), ("journal_entry_id", ASCENDING)], **u)
    db.journal_entries.create_index(
        [("idempotency_key", ASCENDING)], unique=True,
        partialFilterExpression={"idempotency_key": {"$type": "string"}}, name="uniq_idempotency_key",
    )
    db.memory_records.create_index([("tenant_id", ASCENDING), ("memory_id", ASCENDING)], **u)
    db.memory_records.create_index([("tenant_id", ASCENDING), ("customer_id", ASCENDING), ("status", ASCENDING)])
    db.evidence.create_index([("tenant_id", ASCENDING), ("evidence_id", ASCENDING)], **u)
    db.evidence.create_index([("tenant_id", ASCENDING), ("content_hash", ASCENDING)], **u)
    db.agent_actions.create_index([("tenant_id", ASCENDING), ("action_id", ASCENDING)], **u)
    db.dependencies.create_index(
        [("tenant_id", ASCENDING), ("from_node_id", ASCENDING), ("to_node_id", ASCENDING), ("relationship_type", ASCENDING)], **u
    )
    db.dependencies.create_index([("tenant_id", ASCENDING), ("to_node_id", ASCENDING)])
    db.incidents.create_index([("tenant_id", ASCENDING), ("incident_id", ASCENDING)], **u)
    db.incidents.create_index([("tenant_id", ASCENDING), ("detection_key", ASCENDING)], **u)
    db.incidents.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
    db.recovery_plans.create_index([("tenant_id", ASCENDING), ("plan_id", ASCENDING)], **u)
    db.recovery_plans.create_index([("tenant_id", ASCENDING), ("incident_id", ASCENDING)])
    db.policies.create_index([("tenant_id", ASCENDING), ("policy_id", ASCENDING)], **u)
    db.approvals.create_index([("tenant_id", ASCENDING), ("approval_id", ASCENDING)], **u)
    db.approvals.create_index([("tenant_id", ASCENDING), ("incident_id", ASCENDING)])
    db.workflow_events.create_index([("seq", ASCENDING)], **u)
    db.workflow_events.create_index([("tenant_id", ASCENDING), ("seq", ASCENDING)])
    db.memory_outbox.create_index([("tenant_id", ASCENDING), ("outbox_id", ASCENDING)], **u)
    db.memory_outbox.create_index([("status", ASCENDING)])
    db.collection_actions.create_index([("tenant_id", ASCENDING), ("collection_action_id", ASCENDING)], **u)
    db.cash_forecasts.create_index([("tenant_id", ASCENDING), ("version", ASCENDING)], **u)
    # One committed recovery per incident: makes retries/duplicate approvals idempotent.
    db.recovery_executions.create_index([("tenant_id", ASCENDING), ("incident_id", ASCENDING)], **u)
    db.recovery_executions.create_index([("execution_key", ASCENDING)], **u)
    db.learning_runs.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
    db.local_memory_store.create_index([("tenant_id", ASCENDING), ("dataset", ASCENDING)])
    db.sandbox_runs.create_index([("tenant_id", ASCENDING), ("incident_id", ASCENDING)])


def health_check() -> dict:
    s = get_settings()
    t0 = time.perf_counter()
    try:
        client = get_client()
        hello = client.admin.command("hello")
        latency = round((time.perf_counter() - t0) * 1000, 1)
        is_atlas = "mongodb.net" in s.mongodb_uri
        rs = hello.get("setName")
        tx = bool(rs) or hello.get("msg") == "isdbgrid"
        return {
            "name": "mongodb",
            "mode": "LIVE",
            "target": "MongoDB Atlas" if is_atlas else (f"Self-hosted replica set {rs}" if rs else "Standalone mongod"),
            "detail": ("multi-document transactions + change streams supported" if tx
                       else "standalone server: transactions NOT supported"),
            "latency_ms": latency,
            "transactions": tx,
        }
    except PyMongoError as e:  # pragma: no cover - depends on environment
        return {"name": "mongodb", "mode": "ERROR", "target": "", "detail": f"{type(e).__name__}: {str(e)[:160]}", "transactions": False}


def strip_id(doc: dict | None) -> dict | None:
    if doc is None:
        return None
    d = dict(doc)
    d.pop("_id", None)
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = iso(v)
    return d
