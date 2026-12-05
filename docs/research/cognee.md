# Cognee brief for Rewind (verified against cognee 1.6.12, Python 3.11.15, macOS arm64)

**Installed version:** `cognee==1.6.12`, the latest on PyPI as of today. `requires_python = ">=3.10,<3.15"`.
**Scratch venv:** `/private/tmp/claude-501/s/568551962225/scratchpad/research-cognee/venv`
**P** below means `/private/tmp/claude-501/s/568551962225/scratchpad/research-cognee/venv/lib/python3.11/site-packages/cognee`
**Raw docs I downloaded:** `/private/tmp/claude-501/s/568551962225/scratchpad/research-cognee/raw/`
**Scripts I ran:**
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-cognee/scripts/check_gemini_config.py`
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-cognee/scripts/smoke_session.py`

Every signature below comes from `inspect.signature` on the installed package. Behaviour comes from source files under P or from docs.cognee.ai pages (URLs given). I ran a keyless smoke test with `MOCK_EMBEDDING=true` and no LLM calls. It passed: session remember/recall, two users, dataset isolation, `forget`. I did not run the LLM path (permanent graph build, completions, `improve`) because I had no Gemini key.

---

## 1. Exact signatures (installed 1.6.12)

All of these are `async`.

```python
cognee.remember(data: str|list[str]|UploadFile|list[UploadFile]|DataItem|list[DataItem]|MemoryEntry|MemorySource|PresortReport|dict,
    dataset_name: str = 'main_dataset', *, dataset_id: UUID|None=None, session_id: str|None=None,
    chunk_size: int|None=None, chunker=None, custom_prompt: str|None=None, run_in_background: bool=False,
    self_improvement: bool=True, session_ids: list[str]|None=None, dry_run: bool|Literal['presort']=False,
    raise_on_error: bool=True, **kwargs: RememberKwargs) -> RememberResult|DryRunEstimate|PresortReport|dict
```
- Source: `P/api/v1/remember/remember.py`.
- `RememberKwargs` includes `node_set`, `user`, `graph_model`, `extractor`, `summary_method`, `incremental_loading`, `llm_config`, `embedding_config`, `vector_db_config`, `graph_db_config`, `content_type` and others.
- An unknown kwarg raises `TypeError`.

```python
cognee.recall(query_text: str, query_type: SearchType|None=None, *, datasets: list[str]|None=None,
    dataset_ids: list[UUID]|None=None, top_k: int=15, auto_route: bool=True, scope: str|list[str]|None=None,
    system_prompt: str|None=None, system_prompt_path: str='answer_simple_question.txt',
    node_type: type|None=NodeSet, node_name: list[str]|None=None, node_name_filter_operator: str='OR',
    only_context: bool=False, session_id: str|None=None, context_profile: str='qa', record_context_usage: bool=False,
    wide_search_top_k=None, triplet_distance_penalty=None, feedback_influence: float=0.0, verbose=False,
    retriever_specific_config: dict|None=None, response_model: type|None=None, neighborhood_depth=None,
    neighborhood_seed_top_k=None, include_references: bool=False, tool_connections=None, tools_trigger='always',
    code_query: dict|None=None, user: object|None=None, llm_config=None, embedding_config=None) -> list[RecallResponse]
```
- Source: `P/api/v1/recall/recall.py`.
- There is no `**kwargs`. Passing `dataset_name=` raises `TypeError`.

```python
cognee.improve(dataset: str|UUID='main_dataset', *, run_in_background: bool=False, node_name=None (deprecated),
    session_ids: list[str]|None=None, build_global_context_index: bool|None=None, build_truth_subspace: bool=False,
    review_conflicts: bool|None=None, **kwargs: ImproveKwargs[user, feedback_alpha, ...]) -> ImproveResult
```
- Source: `P/api/v1/improve/improve.py`.
- `ImproveResult` fields: `dataset_id`, `dataset_name`, `session_ids`, `stages: list[StageResult]`, `background`, `finished`, `error`.
- It also has `.status` (`running`/`completed`/`errored`/`skipped`), `.stage(name)`, `.stage_summary()` and `await .wait()`.
- `StageResult` fields: `stage`, `status`, `reason`, `error`, `counts`, `duration_ms`. Source: `P/modules/improve/result.py`.
- The page https://www.cognee.ai/agent-workflow-memory shows improve returning a dict keyed by dataset. That does not match 1.6.12, which returns `ImproveResult`.

```python
cognee.forget(*, data_id: UUID|None=None, dataset: str|None=None, dataset_id: UUID|None=None,
    everything: bool=False, memory_only: bool=False, clean_history: bool=False, user=None) -> dict
```
- Source: `P/api/v1/forget/forget.py`.

**Legacy functions that still exist:**
- `add(data, dataset_name='main_dataset', user=None, node_set=None, ..., dataset_id=None, incremental_loading=True, importance_weight=0.5, run_in_background=False, ...)`
- `cognify(datasets=None, user=None, graph_model=KnowledgeGraph, ..., run_in_background=False, custom_prompt=None, extractor=None, ...)`
- `search(query_text, query_type=SearchType.HYBRID_COMPLETION, user=None, datasets=None, dataset_ids=None, ..., top_k=15, node_name=None, only_context=False, session_id=None, ...) -> list[SearchResult]`
- `memify(...)`: deprecated in favour of `improve`.
- `update(data_id, data, dataset_id, user=None, node_set=None, ...) -> dict`
- `delete(data_id, dataset_id, mode='soft', user=None)`: deprecated in favour of `forget`.

**Other helpers:**
- `serve(url=None, api_key=None) -> CloudClient`
- `disconnect(clear_saved=False)`
- `push(dataset, *, target_dataset=None, mode='preserve', url=None, api_key=None, ...)`
- `export(dataset, format='pydantic', destination=None, ...)`
- `wait_for_background_tasks(timeout=None) -> bool`
- `list_conflicts(dataset_id, *, status=None, user=None)`
- `resolve_conflict(conflict_id, *, dataset_id, selected_fact_id, reason=None, user=None)`
- `cognee.session.add_feedback(session_id, qa_id, feedback_text=None, feedback_score=None, user=None)`
- `cognee.session.delete_feedback(session_id, qa_id, user=None)`
- `cognee.session.delete_session(session_id, user=None)`
- `cognee.session.get_session(session_id=None, last_n=None, user=None) -> list[SessionQAEntry]`
- `cognee.session.distill_session(session_id, dataset, user=None, max_batches=None)`
- `cognee.datasets.list_datasets(user=None)`
- `cognee.datasets.list_data(dataset_id, user=None)`
- `cognee.datasets.delete_data(dataset_id, data_id, user=None, mode='soft', delete_dataset_if_empty=False)`
- `cognee.datasets.get_memory_status(dataset_ids)`

**`SearchType` values:** SUMMARIES, CHUNKS, RAG_COMPLETION, HYBRID_COMPLETION, HYBRID_COMPLETION_DECOMPOSITION, GRAPH_COMPLETION, GRAPH_COMPLETION_DECOMPOSITION, GRAPH_SUMMARY_COMPLETION, CYPHER, NATURAL_LANGUAGE, GRAPH_COMPLETION_COT, GRAPH_COMPLETION_CONTEXT_EXTENSION, FEELING_LUCKY, TEMPORAL, CODING_RULES, CHUNKS_LEXICAL, AGENTIC_COMPLETION, CODE, GRAPH_REPORT, BROAD, SKILLS, TRIPLET_COMPLETION (deprecated).

### `RememberResult`
Plain class in `P/api/v1/remember/remember.py:802`.
- Fields: `status` (`running`/`completed`/`errored`/`session_stored`), `dataset_name`, `dataset_id` (str), `session_ids`, `pipeline_run_id`, `error`, `elapsed_seconds`, `content_hash`, `items_processed`.
- `items`: a list of dicts with `"id"` (the data_id to pass to `forget`), `name`, `content_hash`, `token_count`, `mime_type`, `data_size`. Built at remember.py:1055-1087.
- Also `entry_type`, `entry_id` (qa_id for typed entries), `improve` (ImproveResult or None), `improve_error`, `improve_skipped`, `.to_dict()`.
- It is awaitable when `run_in_background=True`. `bool(result)` is True for completed or session_stored.
- A blocking permanent remember whose graph build fails raises `CognifyFailedError` (pass `raise_on_error=False` to get the result object instead).

### What `recall` returns
A list of Pydantic objects with a `source` discriminator. Use attribute access; `.get()` fails. Source: `P/modules/recall/types/RecallResponse.py` and `SearchResultItem.py`.

| `source` | Type | Fields |
|---|---|---|
| `"graph"` | `ResponseGraphEntry` | `kind`, `search_type`, `text` (always renderable: the answer or chunk text), `system_prompt`, `score` (raw distance, lower is better; None for completions), `dataset_id`, `dataset_name`, `metadata` (chunks carry `data_id`, `chunk_id`, `chunk_index`, `document_name`; `metadata.evidence` when `include_references=True`), `raw`, `structured` (filled when `response_model` is set) |
| `"session"` | `ResponseQAEntry` | `time`, `question`, `context`, `answer`, `qa_id`, `feedback_text`, `feedback_score`, `used_graph_element_ids`, ... |
| `"system"` | `ResponseMarkerEntry` | `status` (e.g. `memory_warming_up`, `build_failed`, `memory_extracting`), `text`, `datapoint_count`, `threshold`, `error_class`, `error_message` |
| others | — | `"trace"`, `"session_context"` (`content`, `context_profile`, `session_summary`), `"code"`, `"tools"`, `"skills"` |

**Verified in the smoke test:** a plain-text `remember(..., session_id=...)` comes back from `recall(scope="session")` as `ResponseQAEntry` with `question=''` and `answer=<the text>`.

---

## 2. Per-tenant isolation

**Physical isolation is on by default.**
- With `ENABLE_BACKEND_ACCESS_CONTROL` unset or `true` (the default when ladybug and lancedb support it), every dataset gets its own graph and vector store under `<SYSTEM_ROOT>/databases/<owner_user_uuid>/<dataset_uuid>.lance.db` (plus a graph file).
- Source: the docstring and `backend_access_control_enabled()` in `P/context_global_variables.py`.
- I confirmed the on-disk layout in the smoke test. The import log also prints `multi_tenant=enabled (default (no env vars set))`.

**Dataset names are scoped to their owner.**
- `recall(datasets=["name"])` resolves only datasets owned by the calling `user`. An unknown or foreign name raises `DatasetNotFoundError` for the whole call.
- Verified: user B calling `recall(datasets=["tenant_a"])` raised `DatasetNotFoundError: Dataset(s) not found: 'tenant_a'...`.
- Shared datasets are reachable only via `dataset_ids` plus an ACL grant.

**Cross-tenant risk if you omit `datasets`.**
- If both `datasets` and `dataset_ids` are omitted, recall routes across every dataset the user can read (`P/modules/search/dataset_routing/config.py`).
- When nothing falls within `DATASET_ROUTING_DISTANCE_CUTOFF=0.8`, it searches all readable datasets.
- If one cognee user owns every tenant's dataset, this leaks across tenants. Always pass `datasets=[tenant_ds]` or `dataset_ids=[...]`.

**Recommended pattern (defense in depth):** one cognee `User` per Rewind tenant, plus one dataset per tenant, with `user=` and `datasets=` passed on every call.
```python
from cognee.modules.users.methods import create_user, get_user_by_email   # create_user(email, password: str|None, ...)
async def tenant_user(tid: str):
    email = f"{tid}@rewind.local"
    return await get_user_by_email(email) or await create_user(email=email, password=None)  # password=None verified working
```
- Sessions are keyed by `(user_id, session_id)`. Verified: user B reading the same `session_id="case-1"` got `[]`.

**`node_set` is for tagging, not security.**
- Use `remember(..., node_set=[...])` and `recall(..., node_name=[...])` to scope within a tenant, e.g. `["disputes", "subscriptions"]`.
- `node_name` does not filter session sources. Do not rely on it alone for tenant isolation.

**Operational caveats:**
- Locks and session-pin checks are in-process only ("no lock across processes yet").
- Run one uvicorn worker, or pin each tenant to one worker.
- Embedded ladybug and lancedb hold file locks.

---

## 3. Sessions and promotion via `improve()`

**Two tiers:**
- `remember(text)` with no `session_id` runs add, cognify, then improve, and writes to the permanent graph.
- `remember(text, session_id=..., dataset_name=...)` writes a raw entry to the session cache (SQLite `cache.db` by default; needs `CACHING=true`, which is the default). It makes no LLM call and writes one Q&A vector to the dataset's store.
- A session is bound to the dataset of its first write. Writing to another `dataset_name` raises `ValueError`.
- TTL is `SESSION_TTL_SECONDS`, default 7 days (Cloud keeps sessions for 1 year).

**Reads:**
- `recall(q, session_id=...)` with no `datasets` and no `query_type` searches the session first (keyword match), and a session hit skips the graph.
- `scope=` takes `"graph"`, `"session"`, `"trace"`, `"session_context"`, `"session_first"`, `"all"` or `"auto"`.
- With caching on, completion recalls also write their Q&A turn into the session. Without a `session_id` it goes to `default_session_<dataset_id>`.

**Promotion:**
- `improve(dataset=..., session_ids=[...])` runs these stages in order: `feedback_weights`, `persist_session_qa` (cognifies the session Q&A into the graph), `persist_agent_traces`, `extract_agent_context`, `distill_sessions`, `update_user_preferences`, `build_truth_subspace`, `review_conflicts`, `global_context_index`.
- It does not audit content: everything in the session, including LLM answers from recall turns, is promoted (agent-workflow-memory page).
- Watermarks mean entries are bridged once.
- Without `session_ids`, only `review_conflicts` (LLM) and `global_context_index` (no LLM) run.
- Example in `raw/improve_quickstart.py`: remember permanent, remember with session and `self_improvement=False`, recall, `improve(dataset, session_ids=[SESSION])`, recall again.

**Auto-promotion is on by default.** `remember(..., session_id=...)` with the default `self_improvement=True` starts a background improve that bridges the session after every write (default `IMPROVE_DEBOUNCE_ENTRIES=1`).

**How to control it (all confirmed in source or docs):**
- Per call: `self_improvement=False`.
- Globally: `IMPROVE_AUTO_ENABLED=false`, the kill switch for both auto-improve paths (`P/api/v1/remember/auto_improve_debounce.py:81`, `remember.py:2295`).
- Throttle: `IMPROVE_DEBOUNCE_ENTRIES=N` / `IMPROVE_DEBOUNCE_SECONDS=S`.
- Runtime gate: `from cognee.modules.improve import register_auto_improve_admission` with `async def check(*, user, dataset_id, session_id, **kw) -> str|None` (None allows, a string skips). It never gates an explicit `improve()`.
- Typed `QAEntry`/`TraceEntry` writes never trigger auto-improve.
- `AUTO_FEEDBACK=false` removes the one extra LLM call per answered session turn (default true).
- `IMPROVE_REVIEW_CONFLICTS=false` skips the LLM conflict review that otherwise runs on every auto-improve after a permanent `remember()`.
- `CACHING=false` turns sessions off entirely.
- `only_context=True` on recall writes nothing to the session.

**Suggested approach for Rewind:** write verified financial facts with permanent `remember()` (no session_id). Use sessions only as scratch with `self_improvement=False`, and call `improve(session_ids=...)` explicitly after a human or agent has verified the session.

---

## 4. Self-hosted with Gemini for LLM and embeddings

Set these before `import cognee`; config is cached on first read.
```dotenv
LLM_PROVIDER=gemini
LLM_MODEL=gemini/gemini-2.5-flash          # litellm form "gemini/<model>"; docs example: gemini/gemini-2.0-flash
LLM_API_KEY=AIza...
EMBEDDING_PROVIDER=gemini
EMBEDDING_MODEL=gemini/gemini-embedding-001
EMBEDDING_DIMENSIONS=768                    # must stay fixed once vectors exist
# EMBEDDING_API_KEY=AIza...                 # optional: falls back to LLM_API_KEY
SYSTEM_ROOT_DIRECTORY=/abs/path/rewind_data/cognee_system   # must be absolute
DATA_ROOT_DIRECTORY=/abs/path/rewind_data/cognee_data
COGNEE_LOGS_DIR=/abs/path/rewind_data/logs  # default ~/.cognee/logs
TELEMETRY_DISABLED=1                        # send_telemetry checks this (P/shared/utils.py:575)
GLINER_AUTO_INSTALL=false                   # stops keyless fallback from pip-installing torch+gliner2 at runtime
AUTO_FEEDBACK=false                         # optional, lower latency
# COGNEE_SKIP_CONNECTION_TEST=true          # optional: skip the 30s LLM preflight connection test
```
- **Docs:** https://docs.cognee.ai/setup-configuration/llm-providers (Gemini AI Studio recipe) and https://docs.cognee.ai/setup-configuration/embedding-providers (Gemini recipe with `gemini-embedding-001` and `768`). The `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_ENDPOINT`, `EMBEDDING_*` names match the pydantic-settings fields in `P/infrastructure/llm/config.py` and `P/infrastructure/databases/vector/embeddings/config.py`.
- **Offline check ran (`check_gemini_config.py`):**
  - Output: `llm: gemini gemini/gemini-2.5-flash`, `emb: gemini gemini/gemini-embedding-001 768`, preflight problems `[]`, `LiteLLMEmbeddingEngine ... 768`, `backend_access_control_enabled: True`.
  - `gemini/gemini-2.5-flash` is my choice of model string; the docs example uses 2.0-flash. Its availability on Google's side is not verified.
- **Embedding key fallback:** `EMBEDDING_API_KEY` falls back to `LLM_API_KEY` (`P/infrastructure/databases/vector/embeddings/get_embedding_engine.py:181-192`).
- **Dimensions:** cognee passes `dimensions`, and litellm maps it to Gemini `outputDimensionality` (`litellm/llms/vertex_ai/gemini_embeddings/batch_embed_content_transformation.py:440`).
- **Python equivalent:**
  - `cognee.config.set_llm_config({"llm_provider":"gemini","llm_model":"gemini/gemini-2.5-flash","llm_api_key":KEY})`
  - `cognee.config.set_embedding_config({...})`
  - `cognee.config.system_root_directory(path)`, which also repoints the relational, graph and vector paths (`P/api/v1/config/config.py:210`)
  - `cognee.config.data_root_directory(path)`
  - If you set the model in Python, set `llm_provider` explicitly; inference from the model prefix happens only at env load.
- **Configure both sides.** If only the LLM side is set, embeddings default to OpenAI. The preflight then raises `ProviderConfigMismatchError`.

**Default backends** (source defaults):
- Graph: `GRAPH_DATABASE_PROVIDER=ladybug` (replaces Kuzu; `P/infrastructure/databases/graph/config.py:47`)
- Vector: `VECTOR_DB_PROVIDER=lancedb`
- Relational: `DB_PROVIDER=sqlite`
- Session cache: `CACHE_BACKEND=sqlite` with `CACHING=true`

**Default storage paths:**
- `system_root_directory` defaults to `<site-packages>/cognee/.cognee_system`, so data lives inside the venv. The import log confirmed `Database storage: .../site-packages/cognee/.cognee_system/databases`. Always override it.
- `data_root_directory` defaults to `<site-packages>/cognee/.data_storage` (`P/base_config.py`).

---

## 5. Cognee Cloud / hosted API
Docs: https://docs.cognee.ai/cognee-cloud/http-api.md and https://docs.cognee.ai/cognee-cloud/connections/cloud-sdk.md.

- **Base URL:** per workspace, `https://tenant-<id>.aws.cognee.ai` or `https://tenant-<id>.gcp.cognee.ai`. Every route is under `/api/v1/...`; bare `/api` returns 404. `GET /health` is a liveness check.
- **Auth:** header `X-Api-Key: <key>`. The docs also show `X-Tenant-Id` in the Connection panel, but the SDK `CloudClient` sends only `X-Api-Key` (`P/api/v1/serve/cloud_client.py:112`). Bearer tokens and `/api/v1/auth/login` are for self-hosted only.
- **Endpoints** (also the self-hosted server routes; `P/api/client.py:427-520`):
  - `POST /api/v1/add`: multipart; `datasetName`, repeated `raw_data` text fields, files as `data`
  - `POST /api/v1/cognify`: JSON `{"datasets":[...]}`
  - `POST /api/v1/remember`: multipart; `raw_data`/`data`, `datasetName`/`datasetId`, `session_id`, `node_set`, `self_improvement`, `run_in_background`, `custom_prompt`, `chunk_size`, `external_metadata`, `labels`
  - `POST /api/v1/remember/entry`: typed entries
  - `POST /api/v1/recall`: JSON `{"query", "search_type", "datasets"|"dataset_ids", "top_k", "session_id", "node_name", "only_context", "scope", "include_references", "response_schema", "stream"}`; `query` is required. Note the body uses `query`/`search_type`, not `query_text`. `include_references` defaults to true on Cloud.
  - `POST /api/v1/search`: `{"query","search_type",...}`
  - `POST /api/v1/improve`: `{"dataset_name"|"dataset_id","session_ids","run_in_background","build_global_context_index","review_conflicts"}`
  - `POST /api/v1/forget`: `{"dataId","dataset","datasetId","everything","memoryOnly","cleanHistory"}`. Request DTOs accept camelCase or snake_case (`P/api/DTO.py`).
  - `/api/v1/datasets/*`
- **Python client:** the same `cognee` package. `await cognee.serve(url=..., api_key=...)` reads the `COGNEE_SERVICE_URL` / `COGNEE_API_KEY` env vars when args are omitted (`P/api/v1/serve/serve.py:51-52`). After that, remember, recall, improve, forget and visualize go over HTTP.
  - It saves credentials to `~/.cognee/cloud_credentials.json`; `disconnect(clear_saved=True)` removes them.
  - In remote mode, recall returns plain dicts, so use `r["text"]`.
  - Many local-only kwargs are silently dropped remotely, including `user`, `llm_config` and `auto_route`.
  - `remember(session_ids=...)` raises `ValueError` remotely.
- **Cloud errors and limits:** 402 means token budget exhausted (terminal); 403 means no dataset permission; 404 means an unknown dataset name; 413 means the add quota was hit (1 GB / 50k docs per member; `/remember` is exempt); 429 means rate limited.
- **Pricing** (overview page): $0.10 per 1M tokens, $10 starting credit; models are managed, so you do not need your own LLM key.
- **Cloud tenancy:** one API key is one user. Isolate Rewind tenants by dataset and always pass `datasets`. Each workspace runs on Postgres/pgvector with per-dataset storage.

---

## 6. Install size, time and macOS arm64 notes
- **Measured:** `pip install cognee` took 66 s wall (23 s user), installed 171 packages, and the venv is 1.4 GB.
- **Largest packages:** litellm 222M, lance 170M, lancedb 142M, pyarrow 130M, cognee 86M, onnxruntime 85M, pandas 82M. No torch in the base install.
- **Import:** about 4 s on first import. It works on Darwin 27 arm64 with ladybug 0.22.3.
- **Older macOS:** on macOS 13/14 (Darwin 22/23) it pins `ladybug<0.18` and an older onnxruntime (PyPI markers).
- **Pins that may clash with your FastAPI app** (installed versions in brackets):
  - `fastapi>=0.116.2,<1.0` [0.165.2], `starlette>=0.48`
  - `pydantic>=2.13`; `pydantic-settings` has exclusions
  - `openai>=1.80.1` [3.65.0], `litellm<2` [1.112.2]
  - `sqlalchemy>=2.0.39`, `structlog<26`, `websockets<16`, `pandas` [3.1.2]
  - `dlt` is now a core dependency
  - Install cognee first and let it resolve versions.
- **Keyless trap:** if no LLM key is detected, cognee switches to local models. It downloads the fastembed `perplexity-ai/pplx-embed-v1-0.6b` model and auto-installs `gliner2` plus torch at runtime. Set `GLINER_AUTO_INSTALL=false` and make sure the Gemini key is loaded.
- **Fresh state dir:** on a brand-new system dir, user helpers fail with `sqlite3.OperationalError: unable to open database file`. Call `from cognee.modules.engine.operations.setup import setup; await setup()` at FastAPI startup (verified). `remember()` also creates the DBs itself.
- **Side effects:** importing writes logs to `~/.cognee/logs` unless `COGNEE_LOGS_DIR` is set. My first import left one log file there.
- **Blocking calls:** a permanent `remember()` does LLM extraction and blocks for seconds. Use `run_in_background=True` and then `await result`, or FastAPI background tasks. `cognee.wait_for_background_tasks()` exists.
- **Recall:** handle `"system"` marker items, e.g. `memory_warming_up` before the first build finishes.

---

## 7. Deleting, updating and superseding memory
- **One document:** `forget(data_id=UUID, dataset_id=UUID)` or `forget(data_id=..., dataset="name")`. This removes the raw data, graph nodes and edges, vectors and best-effort session replay.
  - It returns the `delete_data` receipt; `status="not_found"` makes it idempotent.
  - `memory_only=True` keeps the raw file.
  - `clean_history=True` also purges the caller's search history.
  - `forget(dataset=...)` drops the whole dataset; verified, it returned `{'dataset_id':..., 'status': 'success', ...}`.
  - `forget(everything=True)` deletes everything the user owns.
  - A dataset target needs `delete` permission.
- **Getting the data_id:**
  - `RememberResult.items[i]["id"]`
  - `cognee.datasets.list_data(dataset_id)`
  - `recall(..., include_references=True)`, then `metadata.evidence[*].data_id`
  - Or pin your own id at ingest with `from cognee.tasks.ingestion.data_item import DataItem` and `DataItem(data=text, data_id=uuid5(...), external_metadata={...}, node_set=[...], literal_text=True)`. The pinned id is honoured (`P/tasks/ingestion/ingest_data.py:386-395`). `DataItem` is not re-exported at top level.
- **Edit in place:** `cognee.update(data_id=, data=, dataset_id=)` keeps the `data_id` and re-extracts only the changed chunks.
- **Superseded facts:** `improve()`'s `review_conflicts` stage is on by default from 1.6.6 and needs an LLM. It labels facts `current` / `superseded` / `conflicting`, using each document's `external_metadata["effective_date"]` (key set by `IMPROVE_EFFECTIVE_DATE_KEY`). Then `cognee.list_conflicts(dataset_id)` and `cognee.resolve_conflict(conflict_id, dataset_id=, selected_fact_id=)` record the accepted fact. Search shows the labels and a "## Fact conflicts" block. I did not run this path.
- **Sessions:** there is no per-entry delete in the public API. Use `cognee.session.delete_session(session_id, user=)` (verified, returns True) or `delete_feedback(session_id, qa_id)`. Lessons already distilled into a dataset must be removed with `forget(data_id=...)`.

---

## 8. Minimal end-to-end snippet
Signatures are verified. I did not run the Gemini path because I had no key.
```python
# rewind_memory.py
import os, asyncio, uuid
os.environ.update({  # must run before `import cognee`
    "LLM_PROVIDER": "gemini", "LLM_MODEL": "gemini/gemini-2.5-flash", "LLM_API_KEY": os.environ["GEMINI_API_KEY"],
    "EMBEDDING_PROVIDER": "gemini", "EMBEDDING_MODEL": "gemini/gemini-embedding-001", "EMBEDDING_DIMENSIONS": "768",
    "SYSTEM_ROOT_DIRECTORY": os.path.abspath("./.rewind_mem/system"), "DATA_ROOT_DIRECTORY": os.path.abspath("./.rewind_mem/data"),
    "COGNEE_LOGS_DIR": os.path.abspath("./.rewind_mem/logs"), "TELEMETRY_DISABLED": "1",
    "GLINER_AUTO_INSTALL": "false", "AUTO_FEEDBACK": "false", "IMPROVE_AUTO_ENABLED": "false",
})
import cognee
from cognee import SearchType
from cognee.modules.engine.operations.setup import setup
from cognee.modules.users.methods import create_user, get_user_by_email

async def tenant_user(tid):
    e = f"{tid}@rewind.local"
    return await get_user_by_email(e) or await create_user(email=e, password=None)

async def main():
    await setup()
    tid = "t42"; ds = f"tenant_{tid}"; user = await tenant_user(tid)

    # 1) permanent memory (add + cognify), scoped to tenant dataset + node_set tags
    r = await cognee.remember(
        "On 2026-11-30 ACME Gym charged $42.10 twice; user disputed the duplicate. Status: refund pending.",
        dataset_name=ds, node_set=["disputes"], self_improvement=False, user=user)
    print(r.status, r.dataset_id, r.items)          # items[0]["id"] is the data_id for forget()

    # 2) recall scoped strictly to this tenant's dataset
    res = await cognee.recall("Which charges did the user dispute?", datasets=[ds], top_k=5,
                              include_references=True, user=user)
    for x in res:
        if x.source == "graph":  print("ANSWER:", x.text, x.metadata.get("evidence"))
        elif x.source == "system": print("MARKER:", x.status, x.text)

    # 3) session scratch memory, then explicit promotion
    await cognee.remember("Agent verified the refund posted on 2026-12-03.", dataset_name=ds,
                          session_id=f"{tid}-case-1", self_improvement=False, user=user)
    imp = await cognee.improve(dataset=ds, session_ids=[f"{tid}-case-1"], user=user)
    print(imp.status, imp.stage_summary())

    # 4) delete one item
    await cognee.forget(data_id=uuid.UUID(r.items[0]["id"]), dataset=ds, user=user)

asyncio.run(main())
```
**Runtime-verified parts (keyless, `MOCK_EMBEDDING=true`):** `setup()`, `create_user(password=None)`, session `remember` returning `status='session_stored'` with `dataset_id`, `recall(scope="session")` returning `ResponseQAEntry`, cross-user isolation, `list_datasets`, `forget(dataset=)`, and `delete_session`.

**Not run:** permanent `remember` extraction with Gemini, completion answers, the `improve` stages, and Cloud calls.
