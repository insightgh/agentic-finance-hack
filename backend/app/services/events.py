"""Append-only workflow event stream (dashboard timeline + audit trail)."""
from __future__ import annotations

import uuid

from app.integrations.mongodb_adapter import get_db, iso, next_seq, run_transaction, strip_id


def emit(tenant_id: str, title: str, *, incident_id: str | None = None, stage: str | None = None,
         agent: str = "rewind", type: str = "info", detail: str = "", level: str = "info",
         data: dict | None = None, session=None) -> dict:
    if session is None:
        # Allocate the sequence number and insert the event in one transaction: the counter document stays
        # write-locked until the event is visible, so a poller that has seen seq N+1 can never miss seq N.
        return run_transaction(lambda s: emit(tenant_id, title, incident_id=incident_id, stage=stage, agent=agent,
                                              type=type, detail=detail, level=level, data=data, session=s))
    ev = {
        "seq": next_seq("workflow_events", session=session),
        "event_id": f"EVT-{uuid.uuid4().hex[:12]}",
        "tenant_id": tenant_id,
        "incident_id": incident_id,
        "ts": iso(),
        "stage": stage,
        "agent": agent,
        "type": type,
        "title": title,
        "detail": detail,
        "level": level,
        "data": data or {},
    }
    get_db().workflow_events.insert_one(dict(ev), session=session)
    return ev


def list_events(tenant_id: str, incident_id: str | None = None, after_seq: int = 0, limit: int = 500) -> list[dict]:
    q: dict = {"tenant_id": tenant_id, "seq": {"$gt": after_seq}}
    if incident_id:
        q["incident_id"] = incident_id
    return [strip_id(d) for d in get_db().workflow_events.find(q).sort("seq", 1).limit(limit)]
