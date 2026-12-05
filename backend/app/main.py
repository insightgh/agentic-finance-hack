"""Rewind — the financial agent that learns how to fix itself (FastAPI entrypoint)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.integrations import mongodb_adapter, providers
from app.services.incident_detector import watcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rewind")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = mongodb_adapter.get_db()
    existing = set(db.list_collection_names())
    for c in mongodb_adapter.COLLECTIONS:
        if c not in existing:
            db.create_collection(c)
    mongodb_adapter.ensure_indexes()
    health = providers.providers_health()
    for k, v in health.items():
        log.info("provider %-9s %-22s %s — %s", k, v.get("name"), v.get("mode"), v.get("detail"))
    watcher.start()
    sb = providers.sandbox()
    if hasattr(sb, "sweep_leaked"):
        import threading

        def _sweep():  # Archil TTLs never reap STOPPED baselines: clear leftovers from crashed runs
            try:
                rep = sb.sweep_leaked(getattr(sb, "sweep_max_age_s", 600))
                log.info("archil startup sweep: %s", rep)
            except Exception as e:  # noqa: BLE001
                log.warning("archil startup sweep failed: %s", e)

        threading.Thread(target=_sweep, name="archil-sweep", daemon=True).start()
    from app.fixtures import scenarios
    from app.fixtures.seed import reset_tenant

    for tid in scenarios.TENANTS:
        if db.tenants.find_one({"tenant_id": tid}) is None:
            log.info("seeding synthetic tenant %s", tid)
            reset_tenant(tid)
    yield
    watcher.stop()


app = FastAPI(title="Rewind", version="0.1.0", lifespan=lifespan,
              description="Autonomous financial recovery agent — synthetic hackathon prototype")
s = get_settings()
app.add_middleware(CORSMiddleware, allow_origins=[s.frontend_url, "http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])

from app.routes.api import router  # noqa: E402

app.include_router(router)
