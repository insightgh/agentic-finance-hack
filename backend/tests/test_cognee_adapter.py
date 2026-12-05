"""Tests for the LIVE Cognee memory adapter (app.integrations.cognee_adapter).

Offline by default:
  * cloud mode  - httpx.MockTransport stands in for Cognee Cloud; requests are asserted field by field.
  * sdk mode    - a fake `cognee` namespace is injected; calls run on the adapter's real dedicated loop thread.
  * embedded    - one subprocess test drives the REAL cognee 1.6.12 SDK offline (fake key + MOCK_EMBEDDING,
                  no LLM calls): lazy import on the loop thread, setup(), per-tenant users, session memory,
                  recall (warm-up marker), forget.
Live: `test_live_smoke` (marked `live`) runs only when COGNEE_API_KEY+COGNEE_BASE_URL or GEMINI_API_KEY is set.

Run:  cd backend && ../.venv/bin/python -m pytest tests/test_cognee_adapter.py -q
"""
from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import traceback
import uuid
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.integrations import cognee_adapter as ca
from app.integrations.base import ProviderError
from app.integrations.cognee_adapter import (CogneeMemoryProvider, distance_to_similarity, map_recall_hits,
                                             parse_tenant, pinned_data_id, tenant_dataset, tenant_email)
from app.integrations.local_providers import format_memory_text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FAKE_COGNEE_KEY = "ck_test_secret_cognee_1234567890"
FAKE_GEMINI_KEY = "AIzaFAKEgeminiKEYforTESTS0000000000"
BASE_URL = "https://tenant-abc.aws.cognee.ai"
RESULT_KEYS = {"memory_id", "text", "score", "provider", "reference"}


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"cognee_api_key": "", "cognee_base_url": "", "gemini_api_key": "", "cognee_mode": "auto"}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def memory(mid: str = "MEM-acme-1", customer: str | None = "CUST-MERIDIAN", content: str = "Meridian pays by wire.") -> dict:
    return {"memory_id": mid, "customer_id": customer, "memory_type": "HEURISTIC", "content": content,
            "status": "ACTIVE", "scope": {"customer_id": customer}, "effective_date": "2026-11-30"}


def assert_no_secrets(*values: Any) -> None:
    blob = json.dumps(values, default=str)
    assert FAKE_COGNEE_KEY not in blob
    assert FAKE_GEMINI_KEY not in blob


# ------------------------------------------------------------------------------------- pure helpers

def test_helpers_dataset_ids_and_scores():
    assert tenant_dataset("acme") == "rewind_acme"
    assert tenant_dataset("a.b c") == "rewind_a_b_c"  # cognee rejects dots/spaces in dataset names
    assert pinned_data_id("acme", "MEM-1") == uuid.uuid5(uuid.NAMESPACE_URL, "rewind:acme:MEM-1")
    assert pinned_data_id("acme", "MEM-1") != pinned_data_id("globex", "MEM-1")
    assert tenant_email("acme") == "acme@rewind.local"
    assert tenant_email("Acme Co").endswith("@rewind.local") and tenant_email("Acme Co") != tenant_email("acme-co")
    assert distance_to_similarity(0.0) == 1.0
    assert distance_to_similarity(0.25) == 0.75
    assert distance_to_similarity(1.7) == 0.0
    assert distance_to_similarity(None) is None and distance_to_similarity("x") is None
    assert parse_tenant(format_memory_text("acme", memory())) == "acme"


def test_map_recall_hits_filters_dedupes_and_ranks():
    acme_a = format_memory_text("acme", memory("MEM-A", "CUST-1", "alpha"))
    acme_b = format_memory_text("acme", memory("MEM-B", None, "beta"))
    globex = format_memory_text("globex", memory("MEM-G", "CUST-1", "foreign"))
    hits = [
        {"source": "graph", "text": acme_a, "score": 0.40, "metadata": {"data_id": "d-a"}, "dataset_name": "rewind_acme"},
        {"source": "graph", "text": acme_a, "score": 0.10, "metadata": {"data_id": "d-a"}, "dataset_name": "rewind_acme"},
        {"source": "graph", "text": f"{ca.SUPERSEDED_PREFIX} by MEM-C\n{acme_b}", "score": 0.6,
         "metadata": {"data_id": "d-b2"}, "dataset_name": "rewind_acme"},
        {"source": "graph", "text": acme_b, "score": 0.05, "metadata": {"data_id": "d-b"}, "dataset_name": "rewind_acme"},
        {"source": "graph", "text": globex, "score": 0.0, "metadata": {}, "dataset_name": "rewind_globex"},
        {"source": "graph", "text": "chunk without any header", "score": 0.0, "metadata": {}},
        {"source": "graph", "text": acme_a, "score": 0.0, "metadata": {}, "dataset_name": "rewind_other"},
        {"source": "system", "status": "memory_warming_up", "text": "warming", "datapoint_count": 0, "threshold": 1},
        {"source": "session", "answer": acme_a, "question": ""},
    ]
    items, debug = map_recall_hits("acme", "CUST-1", "rewind_acme", hits, top_k=8)
    # MEM-A (0.90) outranks MEM-B (0.95) only through the ordering-only customer bonus; scores stay honest
    assert [i["memory_id"] for i in items] == ["MEM-A", "MEM-B"]
    assert [i["memory_id"] for i in map_recall_hits("acme", None, "rewind_acme", hits, 8)[0]] == ["MEM-B", "MEM-A"]
    assert all(set(i) == RESULT_KEYS and i["provider"] == "cognee" for i in items)
    by_id = {i["memory_id"]: i for i in items}
    assert by_id["MEM-A"]["score"] == 0.9 and by_id["MEM-A"]["reference"] == "d-a"
    assert by_id["MEM-B"]["score"] == 0.95 and by_id["MEM-B"]["reference"] == "d-b"
    # the best-scoring duplicate of MEM-B lacked the status line; it is carried over from the superseded copy
    assert by_id["MEM-B"]["text"].startswith(ca.SUPERSEDED_PREFIX)
    assert "foreign" not in json.dumps(items)
    assert debug["dropped_foreign_or_unlabelled"] == 3
    assert debug["markers"][0]["status"] == "memory_warming_up"
    assert debug["ignored_sources"] == {"session": 1}
    items, _ = map_recall_hits("acme", None, "rewind_acme", hits, top_k=1)
    assert len(items) == 1


# ------------------------------------------------------------------------------- construction / selection

def test_construction_selects_backend_without_network_or_import():
    t0 = time.perf_counter()
    cloud = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL + "/api/v1/",
                                               gemini_api_key=FAKE_GEMINI_KEY))
    sdk = CogneeMemoryProvider(make_settings(gemini_api_key=FAKE_GEMINI_KEY))
    assert time.perf_counter() - t0 < 1.0
    assert cloud.backend == "cloud" and cloud._base == BASE_URL and cloud.target == "Cognee Cloud (tenant-abc.aws.cognee.ai)"
    assert cloud._http is None  # no client, no request yet
    assert sdk.backend == "sdk" and sdk._sdk is None and sdk._runner.thread is None  # nothing imported/started
    assert sdk.target.startswith("Cognee SDK ") and "Gemini" in sdk.target
    forced_sdk = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL,
                                                    gemini_api_key=FAKE_GEMINI_KEY, cognee_mode="sdk"))
    assert forced_sdk.backend == "sdk"
    assert CogneeMemoryProvider.name == "cognee"
    assert_no_secrets(cloud.target, sdk.target)


@pytest.mark.parametrize("overrides, needle", [
    ({}, "UNCONFIGURED"),
    ({"cognee_mode": "cloud", "gemini_api_key": FAKE_GEMINI_KEY}, "COGNEE_MODE=cloud"),
    ({"cognee_mode": "sdk", "cognee_api_key": FAKE_COGNEE_KEY, "cognee_base_url": BASE_URL}, "COGNEE_MODE=sdk"),
    ({"cognee_mode": "bogus", "gemini_api_key": FAKE_GEMINI_KEY}, "unknown COGNEE_MODE"),
    ({"cognee_mode": "off", "gemini_api_key": FAKE_GEMINI_KEY}, "off"),
    ({"cognee_api_key": FAKE_COGNEE_KEY, "cognee_base_url": "tenant-abc.aws.cognee.ai"}, "absolute http"),
])
def test_construction_errors(overrides, needle):
    with pytest.raises(ProviderError, match=needle) as exc:
        CogneeMemoryProvider(make_settings(**overrides))
    assert_no_secrets(str(exc.value))


def test_sdk_env_mapping(tmp_path):
    p = CogneeMemoryProvider(make_settings(gemini_api_key=FAKE_GEMINI_KEY, gemini_model="gemini-4-hydrogen",
                                           gemini_embedding_model="gemini-embedding-001",
                                           cognee_data_dir=str(tmp_path / "cg")))
    env = p._sdk_env()
    assert env["LLM_PROVIDER"] == "gemini" and env["LLM_MODEL"] == "gemini/gemini-4-hydrogen"
    assert env["LLM_API_KEY"] == FAKE_GEMINI_KEY and env["EMBEDDING_API_KEY"] == FAKE_GEMINI_KEY
    assert env["EMBEDDING_PROVIDER"] == "gemini" and env["EMBEDDING_MODEL"] == "gemini/gemini-embedding-001"
    assert env["EMBEDDING_DIMENSIONS"] == "768"
    for key, sub in (("SYSTEM_ROOT_DIRECTORY", "system"), ("DATA_ROOT_DIRECTORY", "data"), ("COGNEE_LOGS_DIR", "logs")):
        assert os.path.isabs(env[key]) and env[key] == str(tmp_path / "cg" / sub)
    assert env["TELEMETRY_DISABLED"] == "1" and env["GLINER_AUTO_INSTALL"] == "false"
    assert env["AUTO_FEEDBACK"] == "false" and env["IMPROVE_AUTO_ENABLED"] == "false"
    assert env["COGNEE_ENV_FILE"] == str(tmp_path / "cg" / "cognee.env")  # never the project .env
    p2 = CogneeMemoryProvider(make_settings(gemini_api_key=FAKE_GEMINI_KEY, gemini_model="gemini/gemini-2.5-flash"))
    assert p2._sdk_env()["LLM_MODEL"] == "gemini/gemini-2.5-flash"
    assert os.path.isabs(p2._sdk_env()["SYSTEM_ROOT_DIRECTORY"])


# ----------------------------------------------------------------------------------------- cloud mode

def parse_multipart(request: httpx.Request) -> dict[str, list[dict]]:
    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    msg = BytesParser(policy=HTTP).parsebytes(raw)
    fields: dict[str, list[dict]] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fields.setdefault(name, []).append({"filename": part.get_filename(),
                                            "value": part.get_payload(decode=True).decode("utf-8")})
    return fields


@pytest.fixture
def cloud():
    calls: list[httpx.Request] = []
    routes: dict[tuple[str, str], Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        fn = routes.get((request.method, request.url.path))
        return fn(request) if fn else httpx.Response(500, json={"error": f"unexpected {request.url.path}"})

    p = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL))
    p._transport = httpx.MockTransport(handler)
    yield SimpleNamespace(p=p, calls=calls, routes=routes)
    p.close()


def ok_remember(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"status": "completed", "dataset_name": "rewind_acme", "dataset_id": "ds-1",
                                     "items": [{"id": "data-123", "name": "text_x.txt"}], "elapsed_seconds": 3.2})


def test_cloud_remember_sends_permanent_multipart(cloud):
    cloud.routes[("POST", "/api/v1/remember")] = ok_remember
    mem = memory()
    out = cloud.p.remember_verified("acme", mem)
    assert out == {"reference": "data-123", "dataset": "rewind_acme", "provider": "cognee", "mode": "LIVE",
                   "detail": out["detail"]}
    req = cloud.calls[-1]
    assert str(req.url) == BASE_URL + "/api/v1/remember"
    assert req.headers["X-Api-Key"] == FAKE_COGNEE_KEY
    assert req.headers["content-type"].startswith("multipart/form-data")
    f = parse_multipart(req)
    assert f["datasetName"][0]["value"] == "rewind_acme"
    assert f["self_improvement"][0]["value"] == "false" and f["run_in_background"][0]["value"] == "false"
    assert "session_id" not in f  # permanent memory
    assert f["node_set"][0]["value"] == "CUST-MERIDIAN"
    upload = f["data"][0]
    assert upload["value"] == format_memory_text("acme", mem)
    assert upload["filename"].startswith("text_") and upload["filename"].endswith(".txt")
    meta = json.loads(f["external_metadata"][0]["value"])
    assert meta == [{"memory_id": "MEM-acme-1", "tenant_id": "acme", "customer_id": "CUST-MERIDIAN",
                     "memory_type": "HEURISTIC", "status": "ACTIVE", "effective_date": "2026-11-30"}]
    assert cloud.p.health_check()["mode"] == "LIVE"
    assert_no_secrets(out)


@pytest.mark.parametrize("response", [
    httpx.Response(409, json={"status": "errored", "error": f"pipeline failed with {FAKE_COGNEE_KEY}"}),
    httpx.Response(200, json={"status": "errored", "error": "graph build failed"}),
    httpx.Response(200, json={"status": "running"}),
    httpx.Response(402, json={"detail": "budget exhausted"}),
])
def test_cloud_remember_failure_raises_and_is_reported(cloud, response):
    cloud.routes[("POST", "/api/v1/remember")] = lambda r: response
    with pytest.raises(ProviderError) as exc:
        cloud.p.remember_verified("acme", memory())
    health = cloud.p.health_check()
    assert health["mode"] == "ERROR" and "remember" in health["detail"]
    assert len(cloud.calls) == 1  # health used the recorded failure, no extra probe
    assert_no_secrets(str(exc.value), health)


def test_cloud_recall_request_and_mapping(cloud):
    acme = format_memory_text("acme", memory("MEM-A", "CUST-1", "alpha"))
    globex = format_memory_text("globex", memory("MEM-G", "CUST-1", "foreign"))
    body = [
        {"source": "graph", "kind": "chunk", "search_type": "CHUNKS", "text": acme, "score": 0.2,
         "dataset_name": "rewind_acme", "metadata": {"data_id": "d-a", "chunk_id": "c1"}},
        {"source": "graph", "kind": "chunk", "search_type": "CHUNKS", "text": globex, "score": 0.0,
         "dataset_name": "rewind_acme", "metadata": {}},
        {"source": "system", "status": "memory_extracting", "text": "partial", "datapoint_count": 1, "threshold": 1},
    ]
    cloud.routes[("POST", "/api/v1/recall")] = lambda r: httpx.Response(200, json=body)
    items = cloud.p.recall_context("acme", "CUST-1", "how does meridian pay?", session_id="sess-1", top_k=3)
    assert items == [{"memory_id": "MEM-A", "text": acme, "score": 0.8, "provider": "cognee", "reference": "d-a"}]
    sent = json.loads(cloud.calls[-1].content)
    assert sent["query"] == "how does meridian pay?" and sent["search_type"] == "CHUNKS"
    assert sent["datasets"] == ["rewind_acme"] and sent["top_k"] >= 3
    assert "session_id" not in sent and "query_text" not in sent
    dbg = cloud.p.last_recall_debug["acme"]
    assert dbg["markers"][0]["status"] == "memory_extracting" and dbg["dropped_foreign_or_unlabelled"] == 1
    assert dbg["session_id_ignored"] is True


def test_cloud_recall_missing_dataset_is_empty_but_other_errors_raise(cloud):
    cloud.routes[("POST", "/api/v1/recall")] = lambda r: httpx.Response(
        404, json={"detail": "Dataset(s) not found: 'rewind_acme'."})
    assert cloud.p.recall_context("acme", None, "anything") == []
    assert cloud.p.health_check()["mode"] == "LIVE"
    cloud.routes[("POST", "/api/v1/recall")] = lambda r: httpx.Response(404, json={"detail": "Not Found"})
    with pytest.raises(ProviderError, match="HTTP 404"):
        cloud.p.recall_context("acme", None, "anything")
    cloud.routes[("POST", "/api/v1/recall")] = lambda r: httpx.Response(500, text="boom")
    with pytest.raises(ProviderError, match="HTTP 500"):
        cloud.p.recall_context("acme", None, "anything")
    assert cloud.p.health_check()["mode"] == "ERROR"


def test_cloud_recall_network_error_raises(cloud):
    def explode(request):
        raise httpx.ConnectError("connection refused", request=request)
    cloud.routes[("POST", "/api/v1/recall")] = explode
    with pytest.raises(ProviderError, match="ConnectError"):
        cloud.p.recall_context("acme", None, "q")


def test_cloud_improve(cloud):
    body = {"status": "completed", "dataset_name": "rewind_acme",
            "stages": [{"stage": "persist_session_qa", "status": "completed"},
                       {"stage": "review_conflicts", "status": "skipped", "reason": "no_llm"}]}
    cloud.routes[("POST", "/api/v1/improve")] = lambda r: httpx.Response(200, json=body)
    out = cloud.p.improve_memory("acme", session_id="sess-9")
    assert out["called"] is True and out["status"] == "completed"
    assert "persist_session_qa=completed" in out["detail"] and "review_conflicts=skipped" in out["detail"]
    sent = json.loads(cloud.calls[-1].content)
    assert sent == {"dataset_name": "rewind_acme", "run_in_background": False, "session_ids": ["sess-9"]}
    cloud.p.improve_memory("acme")
    assert "session_ids" not in json.loads(cloud.calls[-1].content)
    cloud.routes[("POST", "/api/v1/improve")] = lambda r: httpx.Response(
        200, json={"status": "errored", "stages": [{"stage": "review_conflicts", "status": "errored"}]})
    with pytest.raises(ProviderError, match="errored"):
        cloud.p.improve_memory("acme")


def test_cloud_supersede_stores_note_with_same_header_id(cloud):
    cloud.routes[("POST", "/api/v1/remember")] = ok_remember
    out = cloud.p.supersede_memory("acme", "MEM-acme-1", {"memory_id": "MEM-acme-2", "customer_id": "CUST-MERIDIAN"})
    assert out["status"] == "superseded" and "not deleted" in out["detail"]
    f = parse_multipart(cloud.calls[-1])
    note = f["data"][0]["value"]
    assert note.startswith("[rewind-memory-id: MEM-acme-1] [tenant: acme]")
    assert f"{ca.SUPERSEDED_PREFIX} by MEM-acme-2" in note
    assert json.loads(f["external_metadata"][0]["value"])[0]["superseded_by"] == "MEM-acme-2"
    assert "session_id" not in f
    assert all(r.url.path != "/api/v1/forget" for r in cloud.calls)  # never physically deleted


def test_cloud_reset_tenant(cloud):
    cloud.routes[("POST", "/api/v1/forget")] = lambda r: httpx.Response(200, json={"status": "success"})
    cloud.p.reset_tenant("acme")
    assert json.loads(cloud.calls[-1].content) == {"dataset": "rewind_acme"}
    cloud.routes[("POST", "/api/v1/forget")] = lambda r: httpx.Response(404, json={"detail": "Dataset not found"})
    cloud.p.reset_tenant("acme")  # tolerated
    cloud.routes[("POST", "/api/v1/forget")] = lambda r: httpx.Response(500, text="err")
    with pytest.raises(ProviderError):
        cloud.p.reset_tenant("acme")


def test_cloud_session_note_uses_raw_text(cloud):
    cloud.routes[("POST", "/api/v1/remember")] = lambda r: httpx.Response(
        200, json={"status": "session_stored", "dataset_name": "rewind_acme", "session_ids": ["s1"]})
    out = cloud.p.remember_session_note("acme", "s1", "agent scratch note")
    assert out["reference"] == "session:s1" and out["mode"] == "LIVE"
    f = parse_multipart(cloud.calls[-1])
    assert f["session_id"][0]["value"] == "s1" and f["raw_data"][0]["value"] == "agent scratch note"
    assert f["self_improvement"][0]["value"] == "false" and "data" not in f


def test_cloud_health_probe(cloud):
    cloud.routes[("GET", "/api/v1/datasets/")] = lambda r: httpx.Response(401, json={"detail": "Unauthorized"})
    h = cloud.p.health_check()
    assert h["mode"] == "ERROR" and "401" in h["detail"] and h["name"] == "cognee"
    assert set(h) == {"name", "mode", "target", "detail"}
    n = len(cloud.calls)
    assert cloud.p.health_check()["mode"] == "ERROR" and len(cloud.calls) == n  # cached ~30 s
    assert_no_secrets(h)

    fresh = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL))
    seen: list[httpx.Request] = []
    fresh._transport = httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json=[]))[1])
    h = fresh.health_check()
    assert h["mode"] == "LIVE" and "probe" in h["detail"]
    assert seen[0].url.path == "/api/v1/datasets/" and seen[0].headers["X-Api-Key"] == FAKE_COGNEE_KEY
    fresh.health_check()
    assert len(seen) == 1  # LIVE comes from the recorded success, no re-probe
    fresh.close()


def test_cloud_concurrent_health_checks_share_one_probe():
    p = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL))
    seen: list[httpx.Request] = []

    def slow_ok(request):
        seen.append(request)
        time.sleep(0.4)
        return httpx.Response(200, json=[])
    p._transport = httpx.MockTransport(slow_ok)
    results: list[dict] = []
    workers = [threading.Thread(target=lambda: results.append(p.health_check())) for _ in range(3)]
    t0 = time.perf_counter()
    for w in workers:
        w.start()
    for w in workers:
        w.join(5)
    assert time.perf_counter() - t0 < 3.0
    assert [r["mode"] for r in results] == ["LIVE"] * 3 and len(seen) == 1
    p.close()


def test_cloud_health_unreachable_is_error_and_fast():
    p = CogneeMemoryProvider(make_settings(cognee_api_key=FAKE_COGNEE_KEY, cognee_base_url=BASE_URL))

    def refuse(request):
        raise httpx.ConnectError("unreachable", request=request)
    p._transport = httpx.MockTransport(refuse)
    t0 = time.perf_counter()
    h = p.health_check()
    assert h["mode"] == "ERROR" and time.perf_counter() - t0 < 3.0
    p.close()


# ------------------------------------------------------------------------------------------- sdk mode

@dataclasses.dataclass
class FakeDataItem:  # mirrors cognee.tasks.ingestion.data_item.DataItem (1.6.12)
    data: Any
    label: str | None = None
    external_metadata: dict | None = None
    system_metadata: dict | None = None
    data_id: uuid.UUID | None = None
    node_set: list[str] | None = None
    literal_text: bool = False
    cognee_path: bool = False


class DatasetNotFoundError(Exception):
    pass


class UpdateTargetNotFoundError(Exception):
    pass


class FakeImproveResult:
    def __init__(self, status: str, stages: list[tuple[str, str]], error: str | None = None):
        self.status, self._stages, self.error = status, stages, error

    def stage_summary(self) -> str:
        return ",".join(f"{a}={b}" for a, b in self._stages)


class FakeCognee:
    """Stands in for the `cognee` module; records every call and the thread it ran on."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.threads: set[int] = set()
        self.users: dict[str, SimpleNamespace] = {}
        self.SearchType = SimpleNamespace(CHUNKS="CHUNKS")
        self.datasets = SimpleNamespace(list_datasets=self._list_datasets)
        self.remember_result: Any = SimpleNamespace(status="completed", items=[], dataset_id="ds-1",
                                                    elapsed_seconds=1.5, error=None, after_run_error=None)
        self.recall_hits: list[Any] = []
        self.recall_exc: Exception | None = None
        self.recall_delay = 0.0
        self.update_result: Any = {"status": "incremental", "data_id": "x"}
        self.update_exc: Exception | None = None
        self.improve_result: Any = FakeImproveResult("completed", [("persist_session_qa", "completed")])
        self.forget_exc: Exception | None = None
        self.owned: dict[str, list] = {}

    def _mark(self, name: str, **kw: Any) -> None:
        self.calls.append((name, kw))
        self.threads.add(threading.get_ident())

    async def get_user_by_email(self, email):
        self._mark("get_user_by_email", email=email)
        return self.users.get(email)

    async def create_user(self, email, password):
        self._mark("create_user", email=email, password=password)
        user = SimpleNamespace(id=uuid.uuid4(), email=email)
        self.users[email] = user
        return user

    async def _list_datasets(self, user=None):
        self._mark("list_datasets", user=user)
        return self.owned.get(user.email, []) if user is not None else []

    async def remember(self, data, **kw):
        self._mark("remember", data=data, **kw)
        return self.remember_result

    async def recall(self, query_text, query_type=None, **kw):
        self._mark("recall", query_text=query_text, query_type=query_type, **kw)
        if self.recall_delay:
            await asyncio.sleep(self.recall_delay)
        if self.recall_exc:
            raise self.recall_exc
        return self.recall_hits

    async def update(self, **kw):
        self._mark("update", **kw)
        if self.update_exc:
            raise self.update_exc
        return self.update_result

    async def improve(self, dataset="main_dataset", **kw):
        self._mark("improve", dataset=dataset, **kw)
        return self.improve_result

    async def forget(self, **kw):
        self._mark("forget", **kw)
        if self.forget_exc:
            raise self.forget_exc
        return {"status": "success"}

    def named(self, name: str) -> list[dict]:
        return [kw for n, kw in self.calls if n == name]


def install_fake_sdk(p: CogneeMemoryProvider, fake: FakeCognee) -> None:
    p._sdk = SimpleNamespace(cognee=fake, SearchType=fake.SearchType, create_user=fake.create_user,
                             get_user_by_email=fake.get_user_by_email, DataItem=FakeDataItem,
                             data_item_fields={f.name for f in dataclasses.fields(FakeDataItem)})


@pytest.fixture
def sdk(tmp_path):
    fake = FakeCognee()
    p = CogneeMemoryProvider(make_settings(gemini_api_key=FAKE_GEMINI_KEY, cognee_mode="sdk",
                                           cognee_data_dir=str(tmp_path / "cognee")))
    install_fake_sdk(p, fake)
    p._registry_text = lambda tenant_id, memory_id: None  # no MongoDB in unit tests
    yield SimpleNamespace(p=p, fake=fake)
    p.close()


def graph_hit(text: str, distance: float, data_id: str = "d", dataset: str = "rewind_acme") -> SimpleNamespace:
    return SimpleNamespace(source="graph", text=text, score=distance, dataset_name=dataset,
                           metadata={"data_id": data_id, "chunk_id": f"c-{data_id}"})


def test_sdk_remember_pins_data_id_and_metadata(sdk):
    mem = memory()
    pinned = pinned_data_id("acme", "MEM-acme-1")
    sdk.fake.remember_result.items = [{"id": str(pinned), "name": "text_x.txt"}]
    out = sdk.p.remember_verified("acme", mem)
    assert out["reference"] == str(pinned) and out["dataset"] == "rewind_acme"
    assert out["provider"] == "cognee" and out["mode"] == "LIVE"
    call = sdk.fake.named("remember")[0]
    item = call["data"]
    assert isinstance(item, FakeDataItem)
    assert item.data == format_memory_text("acme", mem) and item.data_id == pinned and item.literal_text is True
    assert item.node_set == ["CUST-MERIDIAN"]
    assert item.external_metadata == {"memory_id": "MEM-acme-1", "tenant_id": "acme", "customer_id": "CUST-MERIDIAN",
                                      "memory_type": "HEURISTIC", "status": "ACTIVE", "effective_date": "2026-11-30"}
    assert call["dataset_name"] == "rewind_acme" and call["self_improvement"] is False
    assert "session_id" not in call and call["user"].email == "acme@rewind.local"
    assert sdk.fake.named("create_user")[0] == {"email": "acme@rewind.local", "password": None}
    assert sdk.p.health_check()["mode"] == "LIVE"


def test_sdk_remember_without_dataitem_falls_back_to_text(sdk):
    sdk.p._sdk.DataItem = None
    sdk.fake.remember_result.items = [{"id": "auto-id"}]
    out = sdk.p.remember_verified("acme", memory(customer=None))
    call = sdk.fake.named("remember")[0]
    assert isinstance(call["data"], str) and call["node_set"] == ["tenant"]
    assert out["reference"] == "auto-id"


def test_sdk_remember_failure_raises_scrubbed(sdk):
    sdk.fake.remember_result = SimpleNamespace(status="errored", items=[],
                                               error=f"litellm AuthenticationError key={FAKE_GEMINI_KEY}")
    with pytest.raises(ProviderError) as exc:
        sdk.p.remember_verified("acme", memory())
    health = sdk.p.health_check()
    assert health["mode"] == "ERROR" and "remember" in health["detail"]
    assert_no_secrets(str(exc.value), health)

    async def boom(data, **kw):
        raise RuntimeError(f"connection reset ({FAKE_GEMINI_KEY})")
    sdk.fake.remember = boom
    with pytest.raises(ProviderError, match="RuntimeError") as exc2:
        sdk.p.remember_verified("acme", memory())
    assert_no_secrets(str(exc2.value))
    # the traceback chain (what log.exception would print) must not carry the key either
    assert FAKE_GEMINI_KEY not in "".join(traceback.format_exception(exc2.value))
    assert exc2.value.__cause__ is None
    with pytest.raises(ProviderError):
        sdk.p.remember_verified("acme", {"content": "no id"})


def test_sdk_recall_scoped_to_tenant_user_and_dataset(sdk):
    sdk.p.remember_verified("acme", memory("MEM-A"))
    sdk.p.remember_verified("globex", memory("MEM-G"))
    acme_text = format_memory_text("acme", memory("MEM-A", "CUST-1", "alpha"))
    sdk.fake.recall_hits = [
        graph_hit(acme_text, 0.3, "d-a"),
        graph_hit(format_memory_text("globex", memory("MEM-G")), 0.0, "d-g"),  # must never leak
        SimpleNamespace(source="system", status="memory_extracting", text="partial", error_class=None, error_message=None),
    ]
    items = sdk.p.recall_context("acme", "CUST-1", "how does meridian pay?", top_k=5)
    assert items == [{"memory_id": "MEM-A", "text": acme_text, "score": 0.7, "provider": "cognee", "reference": "d-a"}]
    call = sdk.fake.named("recall")[-1]
    assert call["query_type"] == "CHUNKS" and call["datasets"] == ["rewind_acme"]
    assert call["user"].email == "acme@rewind.local" and call["top_k"] >= 5
    sdk.fake.recall_hits = []
    sdk.p.recall_context("globex", None, "q")
    call = sdk.fake.named("recall")[-1]
    assert call["datasets"] == ["rewind_globex"] and call["user"].email == "globex@rewind.local"
    users = {u.email: u.id for u in sdk.fake.users.values()}
    assert len(users) == 2 and users["acme@rewind.local"] != users["globex@rewind.local"]


def test_sdk_recall_empty_cases(sdk):
    assert sdk.p.recall_context("never-seen", None, "q") == []
    assert sdk.fake.named("create_user") == [] and sdk.fake.named("recall") == []  # read path creates nothing
    sdk.p.remember_verified("acme", memory())
    sdk.fake.recall_exc = DatasetNotFoundError("Dataset(s) not found: 'rewind_acme'")
    assert sdk.p.recall_context("acme", None, "q") == []
    assert sdk.p.recall_context("acme", None, "   ") == []
    sdk.fake.recall_exc = RuntimeError("vector store locked")
    with pytest.raises(ProviderError, match="vector store locked"):
        sdk.p.recall_context("acme", None, "q")


def test_sdk_coroutines_run_on_one_dedicated_thread(sdk):
    sdk.p.remember_verified("acme", memory())
    sdk.p.recall_context("acme", None, "q")
    sdk.p.improve_memory("acme")
    results: list[Any] = []
    workers = [threading.Thread(target=lambda: results.append(sdk.p.recall_context("acme", None, "q"))) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(10)
    assert len(results) == 4
    loop_thread = sdk.p._runner.thread
    assert sdk.fake.threads == {loop_thread.ident}
    assert loop_thread.ident != threading.get_ident() and loop_thread.daemon


def test_sdk_supersede_updates_in_place(sdk):
    mem = memory()
    pinned = pinned_data_id("acme", "MEM-acme-1")
    sdk.fake.remember_result.items = [{"id": str(pinned)}]
    sdk.p.remember_verified("acme", mem)
    acme_user = sdk.fake.users["acme@rewind.local"]
    sdk.fake.owned["acme@rewind.local"] = [SimpleNamespace(id="ds-uuid", name="rewind_acme", owner_id=acme_user.id)]
    out = sdk.p.supersede_memory("acme", "MEM-acme-1", {"memory_id": "MEM-acme-2"})
    assert out["status"] == "superseded" and "not deleted" in out["detail"]
    call = sdk.fake.named("update")[0]
    assert call["data_id"] == pinned and call["dataset_id"] == "ds-uuid" and call["user"] is acme_user
    assert call["data"] == (f"{ca.SUPERSEDED_PREFIX} by MEM-acme-2 — not valid for allocation decisions\n"
                            + format_memory_text("acme", mem))
    assert sdk.fake.named("forget") == []
    sdk.p.supersede_memory("acme", "MEM-acme-1", {"memory_id": "MEM-acme-3"})  # never stacks status lines
    assert sdk.fake.named("update")[1]["data"].count(ca.SUPERSEDED_PREFIX) == 1
    sdk.fake.update_result = {"status": "failed", "error": {"message": "cognify errored"}}
    with pytest.raises(ProviderError, match="failed"):
        sdk.p.supersede_memory("acme", "MEM-acme-1", None)


def test_sdk_supersede_not_found_and_registry_fallback(sdk):
    assert sdk.p.supersede_memory("ghost", "MEM-x", None)["status"] == "not_found"
    sdk.p.remember_verified("acme", memory("MEM-other"))
    user = sdk.fake.users["acme@rewind.local"]
    sdk.fake.owned["acme@rewind.local"] = [SimpleNamespace(id="ds-uuid", name="rewind_acme", owner_id=user.id)]
    sdk.p._registry_text = lambda t, m: format_memory_text(t, {"memory_id": m, "content": "from registry"})
    sdk.fake.update_exc = UpdateTargetNotFoundError("no such data")
    assert sdk.p.supersede_memory("acme", "MEM-unsynced", None)["status"] == "not_found"
    assert "from registry" in sdk.fake.named("update")[0]["data"]
    assert sdk.fake.named("update")[0]["data_id"] == pinned_data_id("acme", "MEM-unsynced")


def test_sdk_improve(sdk):
    with pytest.raises(ProviderError, match="no Cognee memory"):
        sdk.p.improve_memory("nobody")
    assert sdk.p._last_err is None  # caller-state problem, not a provider failure
    sdk.p.remember_verified("acme", memory())
    out = sdk.p.improve_memory("acme", session_id="sess-1")
    assert out == {"called": True, "status": "completed", "detail": out["detail"]}
    assert "persist_session_qa=completed" in out["detail"]
    call = sdk.fake.named("improve")[-1]
    assert call["dataset"] == "rewind_acme" and call["session_ids"] == ["sess-1"]
    assert call["user"].email == "acme@rewind.local"
    sdk.p.improve_memory("acme")
    assert "session_ids" not in sdk.fake.named("improve")[-1]
    sdk.fake.improve_result = FakeImproveResult("errored", [("review_conflicts", "errored")], error="llm down")
    with pytest.raises(ProviderError, match="review_conflicts=errored"):
        sdk.p.improve_memory("acme")


def test_sdk_reset_tenant(sdk):
    sdk.p.reset_tenant("nobody")  # no user -> nothing to forget, no error
    assert sdk.fake.named("forget") == []
    sdk.p.remember_verified("acme", memory())
    sdk.p.reset_tenant("acme")
    call = sdk.fake.named("forget")[-1]
    assert call["dataset"] == "rewind_acme" and call["user"].email == "acme@rewind.local"
    sdk.fake.forget_exc = DatasetNotFoundError("gone")
    sdk.p.reset_tenant("acme")
    sdk.fake.forget_exc = RuntimeError("locked")
    with pytest.raises(ProviderError):
        sdk.p.reset_tenant("acme")


def test_sdk_session_note(sdk):
    sdk.fake.remember_result = SimpleNamespace(status="session_stored", items=[])
    out = sdk.p.remember_session_note("acme", "sess-1", "scratch")
    assert out["reference"] == "session:sess-1" and out["session_id"] == "sess-1"
    call = sdk.fake.named("remember")[-1]
    assert call["data"] == "scratch" and call["session_id"] == "sess-1" and call["self_improvement"] is False


def test_sdk_timeout_raises(sdk, monkeypatch):
    sdk.p.remember_verified("acme", memory())
    monkeypatch.setattr(ca, "RECALL_TIMEOUT_S", 0.2)
    sdk.fake.recall_delay = 2.0
    t0 = time.perf_counter()
    with pytest.raises(ProviderError, match="timed out"):
        sdk.p.recall_context("acme", None, "q")
    assert time.perf_counter() - t0 < 1.5
    assert sdk.p.health_check()["mode"] == "ERROR"


def test_sdk_health_probe(sdk):
    h = sdk.p.health_check()
    assert h["mode"] == "LIVE" and "list_datasets probe OK" in h["detail"] and "not yet exercised" in h["detail"]
    assert set(h) == {"name", "mode", "target", "detail"} and h["name"] == "cognee"
    assert sdk.fake.named("list_datasets")[0]["user"].email == ca._PROBE_EMAIL
    sdk.p.health_check()
    assert len(sdk.fake.named("list_datasets")) == 1
    assert_no_secrets(h)


def test_sdk_health_while_warming_up_and_init_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "HEALTH_BUDGET_S", 0.3)
    p = CogneeMemoryProvider(make_settings(gemini_api_key=FAKE_GEMINI_KEY, cognee_data_dir=str(tmp_path)))
    release = threading.Event()

    async def slow_init():
        while not release.is_set():
            await asyncio.sleep(0.02)
        raise ImportError(f"cannot import cognee (key {FAKE_GEMINI_KEY})")
    p._a_init = slow_init
    t0 = time.perf_counter()
    h = p.health_check()
    assert time.perf_counter() - t0 < 1.5
    assert h["mode"] == "ERROR" and "warming up" in h["detail"]
    release.set()
    time.sleep(0.2)
    h = p.health_check()
    assert h["mode"] == "ERROR" and "initialisation failed" in h["detail"]
    with pytest.raises(ProviderError, match="initialisation failed"):
        p.recall_context("acme", None, "q")
    assert_no_secrets(h)
    p.close()


# ---------------------------------------------------------------- real embedded SDK, offline (subprocess)

EMBEDDED_SCRIPT = textwrap.dedent("""
    import json, os, sys, time, uuid
    sys.path.insert(0, sys.argv[1])
    from app.config import Settings
    from app.integrations.cognee_adapter import CogneeMemoryProvider
    s = Settings(_env_file=None, gemini_api_key="AIzaFAKEofflineKEY000000000000000000", cognee_mode="sdk",
                 cognee_api_key="", cognee_base_url="", cognee_data_dir=sys.argv[2])
    out = {}
    t0 = time.time()
    p = CogneeMemoryProvider(s)
    out["construct_s"] = time.time() - t0
    out["imported_at_construction"] = "cognee" in sys.modules
    h = p.health_check()
    out["first_health"] = h
    deadline = time.time() + 150
    while h["mode"] != "LIVE" and "warming up" in h["detail"] and time.time() < deadline:
        time.sleep(0.5)
        h = p.health_check()
    out["health"] = h
    out["loop_thread"] = p._runner.thread.name
    out["env"] = {k: os.environ.get(k) for k in ("LLM_PROVIDER", "LLM_MODEL", "EMBEDDING_PROVIDER",
                                                  "IMPROVE_AUTO_ENABLED", "SYSTEM_ROOT_DIRECTORY")}
    out["decoy_secret_loaded"] = "REWIND_DECOY_SECRET" in os.environ
    from cognee.shared.env_file import load_env_file
    out["cognee_env_file"] = load_env_file()
    item = p._sdk.DataItem(data="x", data_id=uuid.uuid4(), external_metadata={"memory_id": "M"},
                           node_set=["tenant"], literal_text=True)
    out["dataitem"] = [type(item).__module__, item.literal_text, "literal_text" in p._sdk.data_item_fields]
    out["recall_unknown"] = p.recall_context("nobody", None, "anything")
    out["note"] = p.remember_session_note("t1", "s1", "[rewind-memory-id: M1] [tenant: t1] scratch note")
    out["note_t2"] = p.remember_session_note("t2", "s1", "[rewind-memory-id: M2] [tenant: t2] other tenant")
    out["users"] = sorted(str(u.email) for u in p._users.values())
    out["recall_t1"] = p.recall_context("t1", None, "scratch note")
    out["debug_t1"] = p.last_recall_debug.get("t1")
    p.reset_tenant("t1")
    p.reset_tenant("t1")
    p.reset_tenant("t2")
    out["health_after"] = p.health_check()
    p.close()
    print("RESULT " + json.dumps(out, default=str))
""")


@pytest.mark.skipif(importlib.util.find_spec("cognee") is None, reason="cognee SDK not installed")
def test_embedded_sdk_offline_end_to_end(tmp_path):
    """Drives the REAL cognee SDK through the adapter with no network/LLM: fake key, MOCK_EMBEDDING,
    session-only writes.  Runs in a subprocess so cognee's env/config/logging never touch this process."""
    script = tmp_path / "embedded_check.py"
    script.write_text(EMBEDDED_SCRIPT)
    # A decoy project .env in the working directory: `import cognee` would load it with override=True
    # unless the adapter pins COGNEE_ENV_FILE.
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".env").write_text("LLM_MODEL=openai/decoy-should-not-load\nSYSTEM_ROOT_DIRECTORY=/nonexistent/decoy\n"
                                  "REWIND_DECOY_SECRET=decoy-secret-value\n")
    env = {k: v for k, v in os.environ.items()
           if not any(s in k for s in ("API_KEY", "COGNEE", "LLM_", "EMBEDDING_", "GEMINI"))}
    env.update({"MOCK_EMBEDDING": "true", "TELEMETRY_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    proc = subprocess.run([sys.executable, str(script), str(BACKEND_ROOT), str(tmp_path / "cognee")],
                          cwd=project, env=env, capture_output=True, text=True, timeout=300)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")]
    assert proc.returncode == 0 and lines, f"exit={proc.returncode}\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}"
    out = json.loads(lines[-1][len("RESULT "):])
    assert out["construct_s"] < 1.0 and out["imported_at_construction"] is False
    assert out["first_health"]["mode"] in ("ERROR", "LIVE")  # ERROR == "warming up", never a fake LIVE
    assert out["health"]["mode"] == "LIVE", out["health"]
    assert out["loop_thread"] == "rewind-cognee-loop"
    assert out["env"]["LLM_PROVIDER"] == "gemini" and out["env"]["EMBEDDING_PROVIDER"] == "gemini"
    assert out["env"]["IMPROVE_AUTO_ENABLED"] == "false"
    assert out["env"]["SYSTEM_ROOT_DIRECTORY"] == str(tmp_path / "cognee" / "system")
    assert out["env"]["LLM_MODEL"].startswith("gemini/")
    assert out["decoy_secret_loaded"] is False  # the project .env was not pulled into the process env
    assert out["cognee_env_file"] == str((tmp_path / "cognee" / "cognee.env").resolve())
    assert out["dataitem"] == ["cognee.tasks.ingestion.data_item", True, True]
    assert out["recall_unknown"] == []
    assert out["note"]["reference"] == "session:s1" and out["note"]["dataset"] == "rewind_t1"
    assert out["users"] == ["t1@rewind.local", "t2@rewind.local"]
    assert out["recall_t1"] == []  # session scratch is never returned as verified context
    assert out["debug_t1"]["markers"], out["debug_t1"]  # graph never built -> warm-up marker surfaced in debug
    assert out["health_after"]["mode"] == "LIVE"
    assert (tmp_path / "cognee" / "system").is_dir() and (tmp_path / "cognee" / "logs").is_dir()
    assert "AIzaFAKEofflineKEY" not in json.dumps(out)


# --------------------------------------------------------------------------------------------- live

LIVE_CLOUD = bool(os.getenv("COGNEE_API_KEY") and os.getenv("COGNEE_BASE_URL"))
LIVE_SDK = bool(os.getenv("GEMINI_API_KEY"))


@pytest.mark.live
@pytest.mark.skipif(not (LIVE_CLOUD or LIVE_SDK),
                    reason="live: set COGNEE_API_KEY+COGNEE_BASE_URL (cloud) or GEMINI_API_KEY (self-hosted SDK)")
def test_live_smoke(tmp_path):
    overrides: dict[str, Any] = {}
    if not LIVE_CLOUD:
        overrides["cognee_data_dir"] = str(tmp_path / "cognee")
    p = CogneeMemoryProvider(Settings(**overrides))
    tenant, other = f"livetest{uuid.uuid4().hex[:8]}", f"liveother{uuid.uuid4().hex[:8]}"
    mem = {"memory_id": f"MEM-{tenant}-1", "customer_id": "CUST-LIVE", "memory_type": "HEURISTIC", "status": "ACTIVE",
           "content": "Meridian Freight pays invoices by wire on the 5th; the remittance quotes the PO number, "
                      "not the invoice number."}
    try:
        stored = p.remember_verified(tenant, mem)
        assert stored["mode"] == "LIVE" and stored["reference"] and stored["dataset"] == f"rewind_{tenant}"
        assert p.health_check()["mode"] == "LIVE"
        items = p.recall_context(tenant, "CUST-LIVE", "How does Meridian Freight pay its invoices?")
        assert any(i["memory_id"] == mem["memory_id"] for i in items), (items, p.last_recall_debug.get(tenant))
        assert all(parse_tenant(i["text"]) == tenant for i in items)
        assert p.recall_context(other, None, "How does Meridian Freight pay its invoices?") == []
        sup = p.supersede_memory(tenant, mem["memory_id"], {"memory_id": f"MEM-{tenant}-2", "customer_id": "CUST-LIVE"})
        assert sup["status"] == "superseded", sup
        imp = p.improve_memory(tenant)
        assert imp["called"] is True and imp["status"] in ("completed", "skipped"), imp
    finally:
        try:
            p.reset_tenant(tenant)
        finally:
            p.close()
