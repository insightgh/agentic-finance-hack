"""Shared fixtures for the Rewind backend suite.

Environment isolation (must happen before anything from `app` is imported):
  * MONGODB_DATABASE=rewind_test on the local replica set -- the live dev database `rewind` is never touched.
  * Sponsor keys are blanked so the provider registry picks the LOCAL providers
    (local-memory, local-subprocess sandbox, deterministic-reasoner).
  * ENABLE_CHANGE_STREAMS=false, DEMO_STEP_DELAY_MS=0.

`get_settings()` is lru_cached, so once it has been built with these values the key variables are put back
the way they were: the sibling adapter suites assert that e.g. ARCHIL_API_KEY is *absent* from os.environ and
read live credentials from the environment for their opt-in `live` tests.

Run:  cd backend && ../.venv/bin/python -m pytest -q -p no:cacheprovider tests/
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

TEST_DB = "rewind_test"
LIVE_DB = "rewind"
LOCAL_MONGO_URI = "mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true"
_KEY_VARS = ("GEMINI_API_KEY", "COGNEE_API_KEY", "COGNEE_BASE_URL", "ARCHIL_API_KEY", "ARCHIL_REGION",
             "NIMBLE_API_KEY", "NIMBLE_BASE_URL")
_saved_keys = {k: os.environ.get(k) for k in _KEY_VARS}

os.environ.update({
    "MONGODB_URI": os.environ.get("REWIND_TEST_MONGODB_URI", LOCAL_MONGO_URI),
    "MONGODB_DATABASE": TEST_DB,
    "ENABLE_CHANGE_STREAMS": "false",
    "DEMO_STEP_DELAY_MS": "0",
    "SCENARIO_DATE": "2026-12-05",
    "APPROVAL_TTL_MINUTES": "30",
    "ADMIN_TOKEN": "rewind-test-admin-token",
    "EVIDENCE_SIGNING_KEY": "rewind-test-synthetic-issuer-key",
    "TRUSTED_EVIDENCE_SOURCES": "synthetic-bank-remittance-feed",
    **{k: "" for k in _KEY_VARS},
})

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import get_settings  # noqa: E402

SETTINGS = get_settings()  # frozen (lru_cache) with the test environment above
for _k, _v in _saved_keys.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

import pytest  # noqa: E402
from pymongo.errors import PyMongoError  # noqa: E402

from app.fixtures import scenarios  # noqa: E402
from app.fixtures.seed import publish_remittance, reset_tenant  # noqa: E402
from app.integrations import mongodb_adapter, providers  # noqa: E402
from app.integrations.mongodb_adapter import strip_id  # noqa: E402
from app.services import demo, incident_detector, ledger, recovery_orchestrator  # noqa: E402

TENANTS = ("acme", "borealis")
HEURISTIC = {t: f"MEM-{t}-meridian-heuristic" for t in TENANTS}
MERIDIAN = scenarios.MERIDIAN
RESTING = {"RECOVERED", "FAILED", "STALE_STATE", "REJECTED", "INSUFFICIENT_EVIDENCE", "AWAITING_APPROVAL",
           "MEMORY_SYNC_PENDING"}


def _assert_safe_db() -> None:
    s = get_settings()
    if s.mongodb_database != TEST_DB or mongodb_adapter.get_db().name != TEST_DB:
        pytest.exit(f"refusing to run: tests must use database {TEST_DB!r}, got {s.mongodb_database!r}", returncode=3)


def wait_idle(timeout: float = 30.0) -> None:
    """Wait for background recoveries started via start_recovery_async to finish."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with recovery_orchestrator._running_lock:
            if not recovery_orchestrator._running:
                return
        time.sleep(0.02)
    raise AssertionError(f"background recoveries still running: {recovery_orchestrator._running}")


# ------------------------------------------------------------------------------------------------ fixtures
@pytest.fixture(scope="session")
def mongo_db():
    """Session setup: fresh `rewind_test` database with every collection + index (as the app lifespan does)."""
    _assert_safe_db()
    client = mongodb_adapter.get_client()
    try:
        client.admin.command("ping")
    except PyMongoError as e:  # pragma: no cover - environment dependent
        pytest.skip(f"local MongoDB replica set not reachable: {e}")
    assert TEST_DB != LIVE_DB
    client.drop_database(TEST_DB)
    db = mongodb_adapter.get_db()
    existing = set(db.list_collection_names())
    for c in mongodb_adapter.COLLECTIONS:
        if c not in existing:
            db.create_collection(c)
    mongodb_adapter.ensure_indexes()
    names = (providers.memory().name, providers.sandbox().name, providers.reasoning().name)
    if names != ("local-memory", "local-subprocess", "deterministic-reasoner"):
        pytest.exit(f"expected LOCAL providers in tests, got {names}", returncode=3)
    if hasattr(providers, "market_data") and providers.market_data().mode != "LOCAL":
        pytest.exit("expected the LOCAL market-data provider in tests", returncode=3)
    yield db


@pytest.fixture(scope="session")
def default_providers(mongo_db):
    market = providers.market_data() if hasattr(providers, "market_data") else None
    return providers.memory(), providers.sandbox(), providers.reasoning(), market


def _restore_providers(defaults) -> None:
    memory_p, sandbox_p, reasoning_p, market = defaults
    providers.set_providers(memory_p, sandbox_p, reasoning_p)
    if market is not None and hasattr(providers, "set_market_provider"):
        providers.set_market_provider(market)


@pytest.fixture
def fresh_tenants(mongo_db, default_providers):
    """Reset both synthetic tenants before the test; restore default providers and drain background work after."""
    _assert_safe_db()
    wait_idle()
    _restore_providers(default_providers)
    for t in TENANTS:
        reset_tenant(t)
    yield mongo_db
    wait_idle()
    _restore_providers(default_providers)


class Flow:
    """Synchronous helpers for driving the incident workflow deterministically."""

    def __init__(self, db):
        self.db = db

    # ---- setup steps
    def create_incident(self, tenant: str) -> dict:
        return demo.create_incident(tenant)

    def deliver_remittance(self, tenant: str) -> tuple[dict, bool]:
        r = scenarios.corrective_remittance()
        return publish_remittance(tenant, r["content"], r["related_entity_ids"])

    def detect(self, tenant: str) -> dict:
        """create_incident + verified remittance + deterministic detection → incident in DETECTED."""
        self.create_incident(tenant)
        ev, _ = self.deliver_remittance(tenant)
        inc, created = incident_detector.detect(tenant, ev)
        assert created and inc["status"] == "DETECTED", inc
        return inc

    def run(self, tenant: str) -> dict:
        """Full synchronous recovery: acme → RECOVERED, borealis → AWAITING_APPROVAL."""
        inc = self.detect(tenant)
        recovery_orchestrator.run_recovery(tenant, inc["incident_id"])
        return self.incident(tenant, inc["incident_id"])

    # ---- reads
    def incident(self, tenant: str, incident_id: str) -> dict:
        return self.db.incidents.find_one({"tenant_id": tenant, "incident_id": incident_id}, {"_id": 0})

    def plans(self, tenant: str, incident_id: str) -> dict[str, dict]:
        return {p["label"]: p for p in self.db.recovery_plans.find({"tenant_id": tenant, "incident_id": incident_id}, {"_id": 0})}

    def approval(self, tenant: str, incident_id: str) -> dict | None:
        return self.db.approvals.find_one({"tenant_id": tenant, "incident_id": incident_id}, {"_id": 0})

    def snapshot(self, tenant: str, context: dict | None = None) -> dict:
        return ledger.build_snapshot(tenant, context)

    @staticmethod
    def market_context() -> dict:
        """The pinned market context the app copies into snapshot.context (empty if the feature is absent)."""
        try:
            from app.services import market_context
        except ImportError:  # pragma: no cover
            return {}
        return market_context.pinned_for_snapshot(ledger.as_of())

    def context(self, inc: dict | None = None) -> dict:
        """Snapshot context as the orchestrator builds it (incident binding + pinned market data)."""
        ctx: dict = {}
        if inc is not None:
            ctx.update(incident_id=inc["incident_id"], payment_id=inc["payment_id"],
                       verified_invoice_id=inc["correct_invoice_id"], evidence_ids=inc["evidence_ids"],
                       verified_amount_cents=int(inc.get("verified_amount_cents") or inc["misallocated_amount_cents"]),
                       customer_id=inc.get("customer_id"))
        m = self.market_context()
        if m:
            ctx["market"] = m
        return ctx

    def ledger(self, tenant: str) -> dict:
        return ledger.ledger_view(tenant)

    def counts(self, tenant: str) -> dict:
        q = {"tenant_id": tenant}
        return {c: self.db[c].count_documents(q) for c in ("journal_entries", "payment_allocations", "recovery_executions",
                                                            "memory_outbox", "incidents", "approvals", "policies")}

    def wait_for(self, tenant: str, incident_id: str, statuses=RESTING, timeout: float = 30.0) -> dict:
        deadline = time.time() + timeout
        inc = None
        while time.time() < deadline:
            inc = self.incident(tenant, incident_id)
            if inc and inc["status"] in statuses:
                with recovery_orchestrator._running_lock:
                    running = incident_id in recovery_orchestrator._running
                if not running:
                    return inc
            time.sleep(0.05)
        raise AssertionError(f"incident {incident_id} did not reach {statuses}: {inc and inc['status']}")

    # ---- human decisions (route functions called directly)
    def approve(self, tenant: str, approval_id: str, feedback_type: str = "ONE_TIME_APPROVAL", note: str = "") -> dict:
        from app.routes import api

        return api.approve(approval_id, api.ApproveBody(tenant_id=tenant, approved_by=f"director@{tenant} (test)",
                                                        feedback_type=feedback_type, note=note))


@pytest.fixture
def flow(fresh_tenants) -> Flow:
    return Flow(fresh_tenants)


@pytest.fixture
def db(fresh_tenants):
    return fresh_tenants


__all__ = ["Flow", "HEURISTIC", "MERIDIAN", "TENANTS", "SETTINGS", "strip_id", "wait_idle"]
