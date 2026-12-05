"""Evidence ingestion with a trusted synthetic issuer.

Only evidence whose source is in TRUSTED_EVIDENCE_SOURCES *and* whose HMAC-SHA256 signature
verifies with the issuer key is marked verified.  Verification is decided here, by trusted
application code — never by a model.  For the hackathon the "bank remittance feed" is a
synthetic issuer; we do not claim an email or LLM-extracted text is proof of anything.
"""
from __future__ import annotations

import hashlib
import hmac

from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.integrations.mongodb_adapter import get_db, strip_id, utcnow
from app.sim.rewind_sim import canonical_json, sha256_hex

REQUIRED_REMITTANCE_FIELDS = ("payment_id", "customer_id", "invoice_id", "amount_cents", "currency")


def sign(content: dict) -> str:
    key = get_settings().evidence_signing_key.encode()
    return hmac.new(key, canonical_json(content).encode(), hashlib.sha256).hexdigest()


def issue_synthetic(source_type: str, source_identifier: str, content: dict, related_entity_ids: list[str]) -> dict:
    """What the trusted synthetic bank feed would deliver (signed envelope)."""
    return {"source_type": source_type, "source_identifier": source_identifier, "content": content,
            "signature": sign(content), "related_entity_ids": related_entity_ids}


def verify(envelope: dict) -> tuple[bool, str]:
    s = get_settings()
    if envelope.get("source_identifier") not in s.trusted_sources:
        return False, f"source '{envelope.get('source_identifier')}' is not a trusted issuer"
    sig = envelope.get("signature")
    if not sig or not hmac.compare_digest(sig, sign(envelope.get("content", {}))):
        return False, "signature missing or invalid"
    if envelope.get("source_type") == "BANK_REMITTANCE":
        missing = [f for f in REQUIRED_REMITTANCE_FIELDS if f not in envelope.get("content", {})]
        if missing:
            return False, f"remittance missing fields {missing}"
        if not isinstance(envelope["content"]["amount_cents"], int):
            return False, "amount_cents must be integer cents"
    return True, "HMAC-SHA256 signature valid (trusted synthetic issuer)"


def ingest(tenant_id: str, envelope: dict, session=None) -> tuple[dict, bool]:
    """Store evidence idempotently (duplicate webhook delivery returns the existing record).
    Returns (evidence_doc, created)."""
    verified, why = verify(envelope)
    content_hash = sha256_hex({"source": envelope.get("source_identifier"), "content": envelope.get("content")})
    doc = {
        "evidence_id": f"EV-{content_hash[:10]}",
        "tenant_id": tenant_id,
        "source_type": envelope.get("source_type", "UNKNOWN"),
        "source_identifier": envelope.get("source_identifier"),
        "content": envelope.get("content", {}),
        "verified": verified,
        "verification": why,
        "content_hash": content_hash,
        "received_at": utcnow(),
        "related_entity_ids": envelope.get("related_entity_ids", []),
    }
    db = get_db()
    existing = db.evidence.find_one({"tenant_id": tenant_id, "content_hash": content_hash}, session=session)
    if existing is not None:
        # duplicate delivery: never attempt the insert (a duplicate-key error would abort an enclosing transaction)
        return strip_id(existing), False
    try:
        db.evidence.insert_one(dict(doc), session=session)
        return strip_id(doc), True
    except DuplicateKeyError:
        existing = db.evidence.find_one({"tenant_id": tenant_id, "content_hash": content_hash}, session=session)
        return strip_id(existing), False


def record_memo(tenant_id: str, payment: dict, session=None) -> dict:
    """The original payment memo is evidence, but never verified proof of allocation intent."""
    content = {"payment_id": payment["payment_id"], "customer_id": payment["customer_id"],
               "memo": payment.get("original_memo", ""), "amount_cents": payment["amount_cents"],
               "currency": payment.get("currency", "USD")}
    doc, _ = ingest(tenant_id, {"source_type": "PAYMENT_MEMO", "source_identifier": "bank-statement-memo",
                                "content": content, "related_entity_ids": [payment["payment_id"]]}, session=session)
    return doc


def lookup_verified_remittance(tenant_id: str, payment_id: str) -> dict | None:
    """Agent tool: query the trusted remittance feed for payment-specific evidence."""
    d = get_db().evidence.find_one({"tenant_id": tenant_id, "source_type": "BANK_REMITTANCE", "verified": True,
                                    "content.payment_id": payment_id}, sort=[("received_at", -1)])
    return strip_id(d)


def get(tenant_id: str, evidence_id: str) -> dict | None:
    return strip_id(get_db().evidence.find_one({"tenant_id": tenant_id, "evidence_id": evidence_id}))
