"""Pinned market context (live via Nimble when configured; labelled LOCAL defaults otherwise).

A recovery plan is validated against a *snapshot*.  Any real-world number the simulator uses (the SOFR
cost of capital, the bank-holiday calendar) is fetched once, stored in MongoDB with its source URLs, fetch
time and content hash, and then copied into the snapshot context of every plan of an incident.  Because
the plan hash binds the base-snapshot hash, a later change in market data can never silently change what
was validated: the commit re-derives the same snapshot from the plan's pinned context.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from app.config import get_settings
from app.integrations.mongodb_adapter import get_db, iso, strip_id, utcnow
from app.sim.rewind_sim import sha256_hex

log = logging.getLogger("rewind.market")

HOLIDAY_WINDOW_DAYS = 400  # holidays copied into a snapshot: as_of .. as_of + window


def _fresh(doc: dict, ttl_hours: int) -> bool:
    fetched = doc.get("fetched_at")
    if not fetched:
        return False
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=dt.timezone.utc)
    return utcnow() - fetched < dt.timedelta(hours=ttl_hours)


def latest() -> dict | None:
    return strip_id(get_db().market_context.find_one({}, sort=[("fetched_at", -1)]))


def refresh(as_of: str | None = None, force: bool = False) -> dict:
    """Return the current pinned market context, fetching a new one when stale (or forced)."""
    from app.integrations import providers
    from app.integrations.market_data import LocalMarketData

    s = get_settings()
    as_of = as_of or s.scenario_date
    prov = providers.market_data()
    db = get_db()
    cur = db.market_context.find_one({}, sort=[("fetched_at", -1)])
    if cur and not force and cur.get("provider") == prov.name and _fresh(cur, s.market_context_ttl_hours):
        return strip_id(cur)
    error = None
    try:
        data = prov.fetch(as_of)
    except Exception as e:  # noqa: BLE001 — honest fallback, reported on the record and in health
        error = f"{prov.name}: {type(e).__name__}: {str(e)[:240]}"
        log.warning("market data fetch failed (%s) — using LOCAL defaults", error)
        if cur and cur.get("mode") == "LIVE":
            # keep using the last successfully fetched live values rather than downgrading to defaults
            doc = strip_id(cur)
            doc["stale_reason"] = error
            return doc
        data = LocalMarketData(reason=f"live fetch failed — {error}").fetch(as_of)
    core = {"sofr_bps": data["sofr_bps"], "sofr_effective_date": data.get("sofr_effective_date"),
            "fed_holidays": sorted(set(data.get("fed_holidays") or []))}
    content_hash = sha256_hex(core)
    doc = {
        "context_id": f"MKT-{content_hash[:10]}-{utcnow().strftime('%Y%m%d%H%M%S')}",
        **core,
        "content_hash": content_hash,
        "provider": data.get("provider", prov.name),
        "mode": data.get("mode", prov.mode),
        "detail": data.get("detail", ""),
        "sources": data.get("sources", []),
        "error": error,
        "as_of": as_of,
        "fetched_at": utcnow(),
    }
    db.market_context.insert_one(dict(doc))
    return strip_id(doc)


def for_snapshot(doc: dict | None, as_of: str) -> dict:
    """Compact, deterministic view copied into snapshot.context.market (no timestamps that vary)."""
    if not doc:
        return {}
    start = dt.date.fromisoformat(as_of[:10])
    end = start + dt.timedelta(days=HOLIDAY_WINDOW_DAYS)
    hol = [h for h in doc.get("fed_holidays", []) if start - dt.timedelta(days=7) <= dt.date.fromisoformat(h) <= end]
    return {
        "context_id": doc["context_id"],
        "provider": doc.get("provider"),
        "mode": doc.get("mode"),
        "cost_of_capital_bps": int(doc["sofr_bps"]),
        "sofr_effective_date": doc.get("sofr_effective_date"),
        "fed_holidays": hol,
        "content_hash": doc["content_hash"],
    }


def pinned_for_snapshot(as_of: str | None = None) -> dict:
    s = get_settings()
    as_of = as_of or s.scenario_date
    try:
        return for_snapshot(refresh(as_of), as_of)
    except Exception as e:  # noqa: BLE001 — market context must never block recovery
        log.warning("market context unavailable: %s", e)
        return {}


def view() -> dict[str, Any]:
    d = latest()
    if not d:
        return {"pinned": None}
    out = dict(d)
    if isinstance(out.get("fetched_at"), dt.datetime):
        out["fetched_at"] = iso(out["fetched_at"])
    return {"pinned": out}
