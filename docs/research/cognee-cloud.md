# Cognee Cloud: live brief for Rewind (2026-12-05)

**Status: working.** The key in `.env.live` (`COGNEE_API_KEY`) is valid. I found the tenant base URL from the key alone and ran a full remember, recall, improve and forget roundtrip, both over raw HTTP and through the SDK `cognee.serve()` path. All test data was deleted afterwards.

```
COGNEE_BASE_URL=https://tenant-1ada509c-a65c-4b69-b628-abe7aeb30ad6.gcp.cognee.ai
```
- The workspace runs on **GCP** (`.gcp.`), not the `.aws.` host that `.env.example` suggests.
- The project `.env` currently has `COGNEE_BASE_URL=` and `COGNEE_API_KEY=` **empty**. Both need filling for cloud mode.
- The URL is also saved in `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/base_url.env`.

How to read this brief: **[LIVE]** means I ran it and saw the result today. **[DOCS]** means I only read it in docs, the OpenAPI spec or SDK source. In every request below the key is masked as `***`.

---

## 1. Finding the base URL from an API key [LIVE]

The tenant URL can be discovered. The **Platform API** at `https://api.aws.cognee.ai` accepts the same user key, and it answers even for GCP workspaces. Docs describe it as the "shared Platform API" (`docs.cognee.ai/cognee-cloud/ui/api-keys.md`). Its OpenAPI spec is public at `https://api.aws.cognee.ai/openapi.json`.

| Request (header `X-Api-Key: ***`) | Status, latency | Body (trimmed, identifiers kept) |
|---|---|---|
| `GET https://api.aws.cognee.ai/api/v1/tenants/current/service-url` | 200, about 1 s on the first call | `{"service_url":"https://tenant-1ada509c-…gcp.cognee.ai","service_docs":"…/docs","service_health":null}` |
| `GET …/api/v1/tenants/current` | 200, 38 ms | `{"tenant_id":"1ada509c-…","tenant_name":"Personal Workspace","owner_id":…,"status":"active","last_used_at":…,"service_url":"https://tenant-…gcp.cognee.ai"}` |
| `GET …/api/v1/tenants/me/with-status` (workspace picker; lists every workspace for the key) | 200, 31 ms | `[{"id","name":"Personal Workspace","isOwner":true,"isPersonal":true,"ownerEmail":<redacted>,"status":"active","serviceUrl":"https://tenant-…gcp.cognee.ai"}]` |
| `GET …/api/v1/permissions/tenants/me` | 200 | `[{"id","name"}]` |
| `GET …/api/v1/tenants/{tenant_id}/status` | 200, 842 ms | `{"tenant_id":…,"status":"healthy"}` |
| `GET …/api/v1/users/me`, `…/api-keys/my-user-id` | 200 | user record or user id (not reproduced here) |
| `GET …/api/v1/billing/credits/overview` | 200 | `{"budget":{"remainingUsd":10.0,…},"tenants":[{"maxBudgetUsd":10.0,…}]}` |
| Same `service-url` call **with no key** | 401 | `{"detail":"Unauthorized"}` |
| Same call with `Authorization: Bearer ***` | 401 | `{"detail":"Malformed token"}`. **Bearer does not work; use `X-Api-Key`.** |

**How discovery works:**
- `GET https://api.aws.cognee.ai/api/v1/tenants/current/service-url` returns the URL of the key's active workspace.
- If you need a specific workspace, use `GET /api/v1/tenants/me/with-status` and take `[i].serviceUrl`.
- The SDK does **not** do this lookup. `cognee.serve()` needs `url=` or `COGNEE_SERVICE_URL`.
- The convention `api.<env>.cognee.ai` → `tenant-<id>.<env>.cognee.ai` comes from the SDK's `tests/performance/statistics_percentile/bench_cognee.py`. In practice the control plane is `api.aws` even for a `.gcp` tenant, which matches the `COGNEE_PLATFORM_API_URL` note in `docs.cognee.ai/cognee-cloud/agent-integrations/claude-code.md`.

**If discovery ever fails** (for example, a key that cannot read the Platform API), the user must copy the URL from the Cloud dashboard:
1. Go to `platform.cognee.ai`.
2. In the sidebar, open **Connect → API Keys** (route `/api-keys`).
3. In the **Connection** panel, copy **API base URL** (`https://tenant-<id>.aws|gcp.cognee.ai`).

The URL follows the workspace selected in the top bar. Tenant ID and User ID are shown there too, but they are not needed. [DOCS]

## 2. Tenant checks [LIVE]

Each line below is `request` → status (latency): result.

- `GET {BASE}/health` with **no key** → 200 (about 400 ms).
  - Body: `{"status":"healthy","version":"1.6.11","uptime":…,"components":{"relational_db":{"provider":"postgres"},"vector_db":{"provider":"pgvector"},"graph_db":{"provider":"postgres"},"file_storage":{"provider":"local"}}}`.
  - The **server runs 1.6.11**; the local SDK is 1.6.12.
- `GET {BASE}/api/v1/datasets` (no trailing slash) → **307** redirect to `https://{same host}/api/v1/datasets/`. This happens with or without a key. httpx does not follow redirects by default, so **always use `/api/v1/datasets/`**.
- `GET {BASE}/api/v1/datasets/` with a bad key → 401 `{"detail":"Unauthorized"}` (89 ms).
- `GET {BASE}/api/v1/datasets/` with the key → 200 (about 200-280 ms): `[{"id","name":"default_dataset","createdAt","updatedAt","ownerId"}]`. The onboarding `default_dataset` already existed; I did not touch it.
- `GET {BASE}/api/v1/users/me` → 200 `{"id","email","is_active","is_superuser","is_verified","tenant_id","parent_user_id"}`.
- `GET {BASE}/api/v1/quotas/usage` → 200 `{"storageLimitInBytes":10737418240.0,"storageUsedInBytes":0.0}`.
- `GET {BASE}/api` → 404 `{"detail":"Not Found"}`, as the docs say.

## 3. Full roundtrip over raw HTTP (httpx) [LIVE]

- Script: `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/roundtrip_http.py`.
- Scrubbed records: `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/roundtrip_http.json`.
- Dataset: `rewind_probe_http_20261205_132134`. Every call sends `X-Api-Key: ***`.

| # | Request | Status | Latency |
|---|---|---|---|
| 1 | `POST /api/v1/remember` multipart: `datasetName`, `raw_data=<text>`, `self_improvement=false`, `node_set=rewind_probe`. `run_in_background` omitted, **server default = true**. | 200 `{"status":"running","dataset_name","dataset_id":"2cc39644-…","pipeline_run_id":null,"items_processed":0,"elapsed_seconds":null}`. **No `items`, so no data_id.** | 1.2 s |
| 1b | Poll `GET /api/v1/datasets/status?dataset=<dataset_id>` every 3 s | `{}` for about the first 5 s, then `{"<id>":"DATASET_PROCESSING_STARTED"}`, then `"DATASET_PROCESSING_COMPLETED"` | done after **about 14 s** |
| 2 | `POST /api/v1/remember` multipart: file `data=("rewind_probe_note2.txt", bytes, "text/plain")`, `datasetName`, `run_in_background=false`, `self_improvement=false` | 200 `{"status":"completed","dataset_name","dataset_id","pipeline_run_id","items_processed":2,"elapsed_seconds":7.5,"items":[{"id":"5f5e…(OLD note 1)"},{"id":"202d…(NEW note 2)"}]}` | **8.9 s** (blocking) |
| 3 | `GET /api/v1/datasets/{id}/data` | 200 list of `{"id","name","createdAt","updatedAt","extension","mimeType","rawDataLocation","datasetId","label","externalMetadata","dataSize","contentHash","structure"}` | 240 ms |
| 3b | `GET /api/v1/datasets/{id}/processing-status` | 200 `{"total":2,"completed":2,"pending":0,"items":[{"id","name","completed"}]}` | 230 ms |
| 4 | `POST /api/v1/recall` `{"query","datasets":[ds],"topK":5}` (auto-route) | 200; one `graph_completion` item (HYBRID_COMPLETION). The answer was correct. | **3.5 s** |
| 5 | `POST /api/v1/recall` `{…,"searchType":"CHUNKS","topK":3}` | 200; 2 `chunk` items with `score` = distance (0.448 for the relevant chunk, 0.778 for the other) | **0.84 s** |
| 6 | `POST /api/v1/recall` `{…,"searchType":"GRAPH_COMPLETION","includeReferences":true}` | 200; the answer **plus an `"\n\nEvidence:\n- chunk …"` block appended to `text` and `raw.value`**, and `metadata.evidence` holds 40 entries | 3.3 s |
| 7 | `POST /api/v1/recall` `{…,"onlyContext":true}` | 200; `text` = the prompt the LLM would see (see the session note in §6) | 1.2 s |
| 8 | `POST /api/v1/recall` with `datasets:["rewind_probe_does_not_exist"]` | **404** `{"detail":"Dataset(s) not found: '…'. Dataset names resolve only among the datasets you own in the current tenant; pass dataset_ids for datasets shared with you. [DatasetNotFoundError]"}` | 244 ms |
| 9 | `POST /api/v1/recall` with no `query` | **422** (not 400 as the docs say). Pydantic `detail` list, entry repeated 3 times. | 61 ms |
| 10 | `POST /api/v1/improve` `{"datasetName":ds,"runInBackground":false}` | 200 `ImproveResult`: `{"dataset_id","dataset_name","session_ids":[],"stages":[9 × {"stage","status","reason","error","counts","duration_ms","run"}],"background":false,"finished":true,"error":null,"memify_run":{},"status":"completed"}`. Stages 1-7 were `skipped` (`no_session_ids`); `review_conflicts` completed in 921 ms; `global_context_index` completed in 2.4 s. | **3.7 s** |
| 11 | `POST /api/v1/forget` `{"dataset":ds,"dataId":"<note2 id>"}` | 200 `{"status":"success","dataset_id","data_id","data_record_found":true,"deleted_nodes":7,"deleted_edges":11,"data_remaining":false,"dataset_deleted":false,"search_history_removed":false,"history_cleaned":false}` | 2.8 s |
| 12 | `POST /api/v1/forget` `{"datasetId":"<uuid>"}` | 200 `{"dataset_id","search_history_removed":true,"status":"success","history_cleaned":false}` | 3.7 s |
| 13 | Recall on the forgotten dataset | 404 `DatasetNotFoundError` | 264 ms |

**Snake_case is accepted [LIVE].** Sending an invalid `search_type` or `top_k` returned 422s that name `body.search_type` and `body.top_k`. So `{"query","search_type","datasets","top_k","include_references","only_context","stream"}` is parsed, and camelCase works too.

**Exact `POST /api/v1/recall` JSON:**

Auto-route (no `searchType`) returns a list with one completion item:
```json
[{"kind":"graph_completion","search_type":"HYBRID_COMPLETION",
  "text":"The user disputed ACME Gym’s duplicate $42.10 charge on November 30, 2026. The refund is pending.",
  "system_prompt":null,"score":null,"dataset_id":"2cc39644-0c38-53d2-aca6-8cfe36df82d2",
  "dataset_name":"rewind_probe_http_20261205_132134","metadata":{},
  "raw":{"value":"<same as text>"},"structured":null,"source":"graph"}]
```

`searchType:"CHUNKS"` returns one item per chunk:
```json
{"kind":"chunk","search_type":"CHUNKS","text":"<verbatim chunk text>","system_prompt":null,
 "score":0.4483562070302387,"dataset_id":"…","dataset_name":"…",
 "metadata":{"data_id":"5f5e27df-…","chunk_id":"152a9e67-…","chunk_index":0,"document_name":"text_<sha256(text)>"},
 "raw":{"id","created_at","updated_at","type":"IndexSchema","belongs_to_set":["rewind_probe"],"text","document_id",
        "document_name","chunk_index","feedback_weight":0.5,"importance_weight":0.5,
        "external_metadata":"{\"node_set\": [\"rewind_probe\"]}","score":0.448,…},
 "structured":null,"source":"graph"}
```

How to read these results:
- The top level is always a JSON list, discriminated by `source`. Here it was always `"graph"`.
- A `"system"` marker (`status`, `text`, `datapoint_count`, `threshold`, …) is in the OpenAPI spec but did not appear in my runs.
- With CHUNKS, the `score` is a distance, so **lower is more relevant**.

**Data-id facts [LIVE]:**
- `contentHash` in `/datasets/{id}/data` is `md5(utf-8 text)`.
- A `raw_data` item is named `text_<sha256(text)>`.
- A file upload is named after its filename stem (`rewind_probe_note2.txt` → `rewind_probe_note2`).
- `GET /api/v1/datasets/{id}/data` also takes a `content_hash` query filter. [DOCS: OpenAPI only, not run]

## 4. SDK path: `await cognee.serve(url, api_key)` [LIVE]

Script: `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/sdk_roundtrip.py`.

**How I ran it:**
- A separate process, with these environment settings:
  - `HOME`, `COGNEE_LOGS_DIR`, `SYSTEM_ROOT_DIRECTORY` and `DATA_ROOT_DIRECTORY` all pointed into scratch.
  - `TELEMETRY_DISABLED=1` and `GLINER_AUTO_INSTALL=false`.
- Dataset: `rewind_probe_sdk_20261205_132233`.

**Results:**
- `import cognee` took 1.6 s.
- `serve()` took 0.51 s. It returned a `CloudClient` with `tenant_id` filled from the tenant's `/api/v1/users/me`.
  - On connect it calls `GET /health`, then `GET /api/v1/datasets`. aiohttp follows the 307; the redirect stays on the same `https` host.
- `cognee.remember(text, dataset_name=ds, self_improvement=False)` returned a **plain `dict`** with `{"status":"running",…}` in **0.66 s**.
  - The SDK default `run_in_background=False` is **not sent**: `CloudClient.remember` only adds the field when it is truthy. The server default (`true`) therefore applies.
  - So over `serve()`, remote `remember()` is always fire-and-forget: even an explicit `run_in_background=False` is falsy and is never sent (from reading the source; I did not test the explicit form). You must poll `/api/v1/datasets/status` yourself; the SDK has no remote poller. Processing finished after about 13 s.
- `cognee.recall(q, datasets=[ds], top_k=5)` returned a `list` of **`dict`s** in 3.1 s, with the same shape as the HTTP auto-route example above. The answer was correct.
- `cognee.improve(dataset=ds)` returned an `ImproveResult` with status `completed` in 2.9 s. Stage summary: `review_conflicts=completed,global_context_index=completed`; the other stages were skipped.
- `cognee.forget(dataset=ds)` returned a `dict`: `{"dataset_id","search_history_removed":true,"status":"success","history_cleaned":false}` in 2.9 s.
- `cognee.disconnect(clear_saved=True)` removed the scratch-HOME `~/.cognee/cloud_credentials.json` (verified that it no longer exists). The real `~/.cognee` has no credentials file.

**SDK gotchas [LIVE]:**
- **`import cognee` loads the project `.env` with `override=True`.** The log said `Loaded settings from /Users/adipatel/Desktop/agentic-finance-hack/.env; its values take precedence over preset environment variables.`, even when run from a scratch working directory. The search falls back to the package directory, which sits inside the project `.venv`.
  - Consequence: the empty `COGNEE_API_KEY=` in `.env` will **overwrite** a key exported into the environment.
  - Fixes: pass `url`/`api_key` explicitly, set `COGNEE_ENV_FILE` to a dedicated file, or fill `.env`.
- `serve()` reads `COGNEE_SERVICE_URL`, **not** `COGNEE_BASE_URL`.
- Importing without `COGNEE_LOGS_DIR` writes a log file to `~/.cognee/logs`. My one stray log there was deleted.

## 5. Failure modes

**Observed live:**
- `401 {"detail":"Unauthorized"}` for a bad or missing key.
- `401 {"detail":"Malformed token"}` for Bearer auth.
- `307` on `/api/v1/datasets` without the trailing slash.
- `404 DatasetNotFoundError` for an unknown or deleted dataset name. This means "no memory yet", not an outage.
- `422` for a missing `query` or a bad enum or int.
- Status polling returns `{}` for a few seconds before the pipeline run exists. Do not treat that as done.

**From docs only (`docs.cognee.ai/cognee-cloud/http-api.md`, `workspace-lifecycle.md`):**
- **402** means the token budget is exhausted. It is terminal; do not retry. The budget is now $9.999 of $10.
- **403** `PermissionDeniedError`: missing dataset permission.
- **409** `{"error": …}` on recall, remember or improve for unexpected errors.
- **413**: add quota exceeded. `/remember` is exempt.
- **429**: rate limited. Back off and retry.
- **500**: server error. Search uses the `{"error","detail"}` shape.
- A workspace **sleeps after 3 days idle**. Any authenticated call wakes it, usually in under a minute. The Platform API `GET /api/v1/tenants/{id}/status` can report `suspended`, and its OpenAPI says to `POST /api/v1/tenants/{id}/restore`.
- Plan for a cold first call: warm up with `GET /health` plus `GET /api/v1/datasets/` at startup, and retry 502/503 for about 90 s.

## 6. Behaviour to know

**Recall writes to a hidden per-dataset session [LIVE].**
- Completion recalls without a `session_id` are recorded in `default_session_<dataset_id>`.
- Later completion recalls on the same dataset get a **"Previous conversation:" block of earlier Q&A** in their prompt. I saw this in the `onlyContext` output.
- Inside one tenant's dataset this mixes earlier answers into new ones.
- Options: pass a per-conversation `session_id`, use `CHUNKS` (no LLM; reviewer verified live that a CHUNKS recall created no session row), or delete sessions with `DELETE /api/v1/sessions/{id}`.
- **`forget(dataset)` does not delete these session rows.** I deleted two leftover rows by hand; see §9.

**Other behaviour [LIVE]:**
- `includeReferences:true` appends an "Evidence:" block to the answer text. Strip at `"\n\nEvidence:"` or leave the flag off. It is off by default over HTTP: `metadata` was `{}`.
- **A blocking remember's `items` lists every item that cognify processed, not just the new one.** The order is not stable: in the first run `items[0]` was the *older* document; in the reviewer re-run it was the *newer* one (see Reviewer corrections). To get the new item's `data_id`, look it up by `contentHash == md5(text)` via `GET /api/v1/datasets/{id}/data` (optionally with `?content_hash=`), or by upload filename.
- Dataset ids are deterministic UUIDv5s (`…-5…-…`), so the same name gives the same id.
- Cost of everything above: **about $0.0009** (`spentUsd` 0.00091 from the credits overview).

## 7. Adapter review: `backend/app/integrations/cognee_adapter.py` (read-only; I did not edit it)

1. **The health probe uses `GET /api/v1/datasets` without the trailing slash.** httpx has `follow_redirects=False` by default, so live this returns **307**. `_probe` will report `ERROR "HTTP 307"` even though the key works. Use `/api/v1/datasets/`.
2. **`_cloud_reference` takes `items[0]["id"]`.** Live, `items` lists every processed document in an order that was not stable across runs (oldest-first once, newest-first in the reviewer re-run), so the reference is unreliable once a tenant dataset holds more than one document. The `content_hash` fallback never runs, because the remember response has no top-level `content_hash`. Resolve by md5 or filename instead (§6).
3. **These parts already match live behaviour:**
   - Snake_case recall payload with `include_references:false`: verified accepted.
   - Treating a recall 404 that says "dataset … not found" as empty: verified body text.
   - Remember with `run_in_background=false` expecting `status=="completed"`: verified. One small doc took 8.9 s, well inside the 120 s timeout.
   - `node_set` multipart: verified stored as `belongs_to_set`.
   - Forget by `{"dataset"}`: verified.
   - The improve payload in snake_case (`dataset_name`, `run_in_background`) was **not** sent live; I used camelCase. The docs say both are accepted, and the snake_case test above shows the DTO aliasing works.
4. **Not verified live:**
   - `external_metadata` JSON array.
   - Session-mode remember (`session_id` + `raw_data`, expected `status=session_stored`).
   - `improve` with `session_ids`.
5. The error-message example URL says `.aws.`; this workspace is `.gcp.`. Cosmetic only.

## 8. Recommendation

**Use raw HTTP (httpx), as the backend adapter already does, and not SDK `serve()`.**

- **Why not the SDK:** `serve()` works, but it:
  - pulls in a 1.4 GB dependency tree for what is a thin HTTP client;
  - overrides the environment from the project `.env` on import;
  - writes credentials and logs under `~/.cognee`;
  - silently makes `remember()` asynchronous;
  - returns dicts rather than the documented objects.
- **What raw HTTP gives you:** explicit timeouts, status codes and payloads, and it fits the FastAPI sync/async model.

**Adapter checklist:**
1. Use `COGNEE_BASE_URL` from env. If it is empty, discover it once with `GET https://api.aws.cognee.ai/api/v1/tenants/current/service-url` (`X-Api-Key`), and allow only `*.cognee.ai` hosts.
2. Send only the `X-Api-Key` header. Use `/api/v1/datasets/` with the trailing slash, or set `follow_redirects=True` restricted to the same host.
3. Write: `POST /api/v1/remember` multipart with `run_in_background=false` and `self_improvement=false` (about 9 s blocking for small docs). Alternatively use the default background mode (about 1 s), then poll `/api/v1/datasets/status?dataset=<id>` until `COMPLETED` or `ERRORED`, treating `{}` as pending.
4. After writing, resolve the `data_id` by md5 `contentHash`.
5. Read: `POST /api/v1/recall` with `datasets:[tenant_ds]` always. Use `search_type:"CHUNKS"` for fast (under 1 s), deterministic, LLM-free retrieval, and the default auto or `GRAPH_COMPLETION` for answers (about 3.5 s). Handle 404 as empty.
6. `improve` takes about 4 s. `forget` takes about 3 s per item or dataset. Also delete `default_session_<dataset_id>` on tenant reset.

## 9. Resources created and deleted (tenant `1ada509c-…`)

**Created and deleted:**
- Dataset `rewind_probe_http_20261205_132134` (id `2cc39644-0c38-53d2-aca6-8cfe36df82d2`) with 2 data items (`5f5e27df-…`, `202d0462-…`):
  - item `202d0462` deleted via forget with `dataId`;
  - the dataset deleted via forget with `datasetId`.
- Dataset `rewind_probe_sdk_20261205_132233` (id `06f83b22-eb56-53ed-bef2-4fe4719686cc`) with 1 item: deleted via `cognee.forget(dataset=)`.
- Recall sessions `default_session_2cc39644-…` and `default_session_06f83b22-…`, created implicitly by recall: deleted via `DELETE /api/v1/sessions/{id}`, each returning `{"deleted":true}`.

**Final state, verified:** datasets = `[default_dataset]` (pre-existing, untouched); sessions = `[]`.

**Not created:** no tenants, API keys or other Platform API resources. All Platform API calls were GETs.

**Local cleanup:** one log file that my own `import cognee` wrote to `~/.cognee/logs` was deleted. No key value appears in any file I wrote; I checked with a byte scan of the scratch dir and `~/.cognee`.

## 10. Files

All files are under `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/`:
- Scripts: `common.py` (key loader and scrubber), `probe_discovery.py`, `probe_tenant.py`, `roundtrip_http.py`, `sdk_roundtrip.py`, `snake_case_check.py`, `sessions_check.py`, `sessions_cleanup.py`, `final_check.py`.
- Outputs: `*.out`, `roundtrip_http.json`.
- Docs and specs: `docs/` holds the downloaded cloud doc pages, `platform_openapi.json` (api.aws.cognee.ai) and `tenant_openapi.json` (tenant).

## Reviewer corrections

Independent re-verification on 2026-12-05 (script `/private/tmp/claude-501/s/568551962225/scratchpad/live/cognee/review/verify.py`, output `verify.out` beside it).

1. **`items` order is not oldest-first.** Two blocking `raw_data` remembers into dataset `rewind_review_20261205_132731`: the first returned `items=[A]`; the second returned `items_processed:2`, `items=[B, A]`, i.e. the **new** item first. The original run saw the old item first. Conclusion unchanged and strengthened: never use `items[0]`; resolve the new `data_id` by `contentHash == md5(text)` (confirmed again: both items matched their md5).
2. **CHUNKS recall does not create a `default_session_*` row** (`GET /api/v1/sessions` was empty before and after a CHUNKS recall). The adapter's CHUNKS-only recall therefore does not need session cleanup; completion recalls still do (not re-tested).
3. Re-confirmed live: `X-Api-Key` works; `Authorization: Bearer` gets 401 `Malformed token` on both the Platform API and the tenant; `GET /api/v1/datasets` returns 307 to the slash form; service-url discovery; `forget {datasetId}` then recall gives 404 `DatasetNotFoundError`.
4. Still unverified: the `content_hash` query filter on `/datasets/{id}/data` (a read-only test on the empty `default_dataset` returned 0 rows with and without the filter, which proves nothing).
5. Reviewer resources: dataset `rewind_review_20261205_132731` (id `38dfb049-0a5e-5f67-a7d4-a6eec68dd31e`, items `54390ded-…`, `f0f5ded8-…`) created and deleted via `forget {datasetId}`. Final state: datasets `[default_dataset]`, sessions `[]`.
