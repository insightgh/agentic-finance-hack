# Nimble (web search / extract API) technical brief for Rewind (researched and probed live 2026-12-05)

**Verdict:** Nimble can supply both inputs Rewind needs, and the probes below verified each end to end: the latest SOFR, and the Federal Reserve holiday calendar used for business-day rolling. The extraction path itself is reliable. One blocker and two gotchas shape the integration:

- **Blocker: the provided `NIMBLE_API_KEY` is rejected.** Every keyed call to `https://sdk.nimbleway.com` returned HTTP 401 `{"message":"Invalid API key"}`, and later calls returned `cached rejection`. I tested the documented `Authorization: Bearer <key>` and both Basic variants on the search, extract, usage, agents and tasks endpoints. The key needs to be re-issued or checked at https://online.nimbleway.com/settings/api-keys.
- **How I verified the functional parts anyway:** Nimble officially supports **keyless** Search and Extract with a daily free limit. I verified that live: without an `Authorization` header, `/v2/search` and `/v2/extract` return 200, while other endpoints return 401 `KEYLESS_TOOL_NOT_AVAILABLE`. So every Search/Extract shape, latency and parse result below was observed live in keyless mode. Anything that needs a key (Agents, Usage, Tasks, and keyed rate limits) is **docs only**.
- **Gotcha 1:** for `markets.newyorkfed.org/api/...json`, the default driver and explicit `driver: "vx6"` failed 5 of 5 times with **HTTP 500 after about 108–120 s**. `driver: "auto"` succeeded 4 of 4 times in 1.7–3.4 s.
- **Gotcha 2:** the K.8 holiday page's raw markdown is **not byte-stable**. A Cloudflare email-obfuscation token changes on every fetch. Hash the parsed table, not the raw page.
- **Recommendation:** use Extract on the two official URLs and parse locally. Don't use Search snippets or an Agent for pinned numbers. Search returned three different SOFR values (3.93, 4.02 and 4.03) from third-party sites.

Scratch artifacts (no key in any of them; I checked programmatically):
- Probe scripts: `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/probe.py` and `.../probe2.py`
- Raw responses: `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/out/*.json`
- Async integration sketch, verified live: `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/rewind_nimble.py`
- Sync adapter sketch matching `MarketDataProvider`, verified live: `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/nimble_adapter_sketch.py`
- Downloaded docs (markdown plus OpenAPI): `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/docs/`

---

## 1. Verified live vs docs only

| Fact | Status | Evidence |
|-|-|-|
| Base URL `https://sdk.nimbleway.com/v2` | **Verified live** | All probes |
| The scheme is `Authorization: Bearer <key>` and the scheme name is case-sensitive | **Verified live** | A bad Bearer key returns 401 `Invalid API key`. Lowercase `bearer` returns 401 `no credentials provided` |
| The provided key is invalid | **Verified live** | 401 on `/v2/search`, `/v2/extract`, `/v2/usage`, `/v2/agents` and `/v2/tasks` |
| Basic auth is parsed on the same host (legacy credential format), but the key isn't a valid Basic credential | **Verified live** | `Basic <key>` returns `invalid basic auth encoding`. `Basic b64(key:)` returns `Invalid credentials` |
| Keyless Search and Extract work. Other endpoints need a key | **Verified live** | 200 on search and extract. `GET /v2/agents` and `GET /v2/usage` return 401 `KEYLESS_TOOL_NOT_AVAILABLE` |
| Search request and response shape | **Verified live** | §4.1 |
| Extract request and response shape (`data.html`, `data.markdown`, `metadata.driver`, `query_duration`, `task_id`) | **Verified live** | §4.2 |
| Fetching SOFR JSON and CSV through Extract | **Verified live** | 3.93% effective 2026-12-03, matching a direct fetch from the NY Fed |
| Fetching the Fed K.8 calendar through Extract, with a clean markdown table | **Verified live** | 55 holidays for 2026–2030. Gives 50 Reserve Bank closure dates, **identical** to `backend/app/integrations/market_data.py::fed_holidays_by_rule` |
| Custom `parse` / `parser` (CSS, XPath, JSON selectors) | **Ran live, returned `parsing: {}`** | Tried 3 times with both parser forms in keyless mode. Not known whether it works with a valid key |
| `network_capture` of the SOFR page's XHR | **Ran live, timed out** | `errorMessage: "Request reached timed out"` |
| Rate limits (83 QPS on Extract, 10 QPS on Search, free plan of 5,000 calls/month) | Docs only | Keyless responses carried `ratelimit-limit: 5000` on Extract and `30` or `50` on Search |
| Pricing | Docs only | §6 |
| Agents (`/v2/agents/runs`), Usage, Tasks, async, batch | Docs only | Need a key |
| Python SDK `nimble_python` 1.6.0 | Docs plus PyPI metadata | Not installed. httpx is enough |

---

## 2. Auth, hosts and SDK

- **API host:** `https://sdk.nimbleway.com`. v2 paths: `/v2/search`, `/v2/extract`, `/v2/extract/async`, `/v2/extract/batch`, `/v2/serp`, `/v2/map`, `/v2/crawl`, `/v2/tasks/{id}`, `/v2/tasks/{id}/results`, `/v2/agents/runs`, `/v2/agents/{agent_id}/runs/{run_id}[/result|/events]`, `/v2/usage`, `/v2/extract/templates/...`.
  - The full list comes from `openapi.json`. `securitySchemes` there is `BearerAuth: {type: http, scheme: bearer}`.
  - Legacy `/v1/realtime/serp` still exists in the spec.
  - Docs: https://docs.nimbleway.com/api-reference/introduction.md and https://docs.nimbleway.com/api-reference/openapi.json
- **Auth:** send `Authorization: Bearer $NIMBLE_API_KEY`. Keys are created at https://online.nimbleway.com/settings/api-keys and shown only once.
  - Nimble's agent auth guide says a 401 on first use means the key is "malformed, revoked, or for a different environment" (https://raw.githubusercontent.com/Nimbleway/agent-skills/main/AUTH.md).
- **Keyless mode:** the official docs mention it in three places:
  - "No API key and no account needed to start… Search and Extract up to a daily free limit" (agent-skills install page, in `llms-full.txt`).
  - Governance applies to everything except "Requests made without an API key" (https://docs.nimbleway.com/nimble-sdk/admin/governance.md).
  - Usage can be filtered with `api_key=none` (https://docs.nimbleway.com/api-reference/usage.md).

  The live 401 body on a non-keyless endpoint said "only Search and Extract work without one". The daily keyless limit is not documented numerically.
- **MCP:** `https://mcp.nimbleway.com/mcp` uses OAuth 2.1 with PKCE or a Bearer key, and `https://mcp.nimbleway.com/free` is keyless. Docs only.
- **Official SDKs (docs only):**
  - Python: `pip install nimble_python`, version **1.6.0** (uploaded to PyPI 2026-09-07), Python 3.9 or later. Depends on `httpx<1,>=0.23`, `pydantic`, `anyio`. Repo: https://github.com/Nimbleway/nimble-python
    - API: `Nimble(api_key=...)` or `AsyncNimble`. Calls are `client.search(...)`, `client.extract.run(...)`, `client.agents.run(...)`, `client.agents.runs.get/result(...)`.
    - Docs: https://docs.nimbleway.com/nimble-sdk/sdks/python.md
  - Others: Node `@nimble-way/nimble-js`, Go `github.com/Nimbleway/nimble-go`, CLI `@nimble-way/nimble-cli`.
  - **Not needed:** the venv already has `httpx==0.29.0`, which is pinned in `backend/requirements.txt`, and `requests==2.34.2`. I did not install anything.

---

## 3. Endpoints relevant to Rewind (from docs; shapes confirmed live where marked)

### 3.1 `POST /v2/search` (verified live)
- **Request** (`SearchRequest`):
  - `query` (required)
  - `search_depth`: `"lite"` gives title, url and snippet. `"standard"` is the default and gives a description of about 2K chars.
  - `full_content` (bool, default false; adds a $1/1K surcharge)
  - `max_results` (1–100, default 10)
  - `focus`: `general`, `news`, `location`, `coding`, `academic`, `shopping`, `social`, `geo`, `company` or `creators`
  - `include_domains` / `exclude_domains`
  - `time_range` (`hour`, `day`, `week`, `month` or `year`), or `start_date` / `end_date`
  - `country` (default `US`), `locale` (default `en`)
  - `output_format` (`markdown`, `plain_text` or `simplified_html`)
  - `safe_search`
- **Response:** `{total_results, results:[{title, description, url, content, metadata:{position, entity_type, country, locale}, additional_data?, entities?}], request_id}`
- **`include_answer` is gone:** the changelog says "The legacy `include_answer` option has been removed from the Search API". Some guide pages still mention it.
- **Rate limit:** 10 QPS per account (docs).

### 3.2 `POST /v2/extract` (verified live)
- **Request** (`ExtractPayload`):
  - `url` (required)
  - `driver`: `auto`, `max`, `vx6` (HTTP), `vx8` (JS render), `vx8-pro`, `vx10` (stealth), `vx10-pro`, `vx12` and others
  - `render` (bool or `"auto"`)
  - `formats`: `html`, `markdown`, `screenshot`, `headers` or `links`
  - `markdown_backend`: `full_page` (default) or `main_content` (Readability)
  - `parse` + `parser` (CSS, XPath or JSON selectors with post-processors)
  - `network_capture`, `browser_actions`, `country` / `state` / `city`, `headers`, `cookies`, `method` / `body`, `request_timeout` (ms)
  - `file_parsing_options: {mode: light|pro, max_pages}` (PDF and Office files to markdown; `pro` is LLM-based with OCR)
  - `tag`
- **Response:** `{url, task_id, status: success|error|fatal|blocked|..., status_code (upstream HTTP), data:{html?, markdown?, parsing?, network_capture?, headers?, links?, screenshots?}, metadata:{query_time, query_duration (ms), driver, response_parameters}, warnings?}`
  - If `formats` is omitted, you get `data.html` (for a JSON or CSV URL, that is the raw body text).
- **Errors:** 400, 401, 402 (free allowance used up, resets on the 1st), 403, 422, 429 (`Retry-After`), 500, 501 and 555 (timeout). Nimble retries internally before returning 500 (https://docs.nimbleway.com/nimble-sdk/admin/rate-limits.md).

### 3.3 Agents, `POST /v2/agents/runs` (docs only; needs a key)
- **Request:** `{input, effort: low|medium|high|x-high|max, output_schema?, sources:{allow, block, prioritize, avoid}?, agent_name?, use_case: research|enrichment|dataset_building}`.
- **Run lifecycle:** returns 202 `{id: "task_run_…", web_search_agent_id: "wsa_…", status, is_active}`. Poll `GET /v2/agents/{agent_id}/runs/{run_id}`, then fetch `.../result`, which has `output.content` and `output.trust.{confidence, claims[].citations[].url}`.
- **Side effect:** each run **creates a persistent agent** unless `agent_name` is reused.
- **Cost and latency:** `low` costs $0.025 and takes 10–30 s.
- Docs: https://docs.nimbleway.com/nimble-sdk/web-search-agents/quickstart.md

---

## 4. Live probes (exact requests; the key is never shown)

The common header was `Content-Type: application/json`. Calls labelled "keyless" sent no `Authorization`. Calls labelled "keyed" sent `Authorization: Bearer ***`. Latency is client wall-clock. `qd` is Nimble's `metadata.query_duration`.

### 4.1 Search: "SOFR rate today New York Fed"
```bash
curl -X POST https://sdk.nimbleway.com/v2/search -H 'Authorization: Bearer ***' -H 'Content-Type: application/json' \
  -d '{"query":"SOFR rate today New York Fed","max_results":5}'
```
- **Keyed** (the provided key): 401 in 0.10 s, `text/plain`. Body: `unauthorized: API key validation failed: … {"message":"Invalid API key"}`
- **Keyless, standard depth:** 200 in 0.80 s, headers `ratelimit-limit: 30`, `x-request-id: fd43f9ca-…`. Trimmed response:
  ```json
  {"total_results":5,"request_id":"fd43f9ca-cbbd-4510-b787-ae3f71803719","results":[
    {"title":"SOFR Rate Today: 3.93%","url":"https://www.sofrrate.com/","description":"SOFR is 3.93% as of December 3, 2026. …","content":"",
     "metadata":{"position":1,"entity_type":"SearchResult","country":"US","locale":"en"}},
    {"url":"https://nakedcapitalism.com/2026/12/links-12-5-2026.html","description":"… pushing SOFR to 4.03% a…"},
    {"url":"https://www.tradingview.com/symbols/FRED-SOFR/","description":"SOFR\n\n4.02 R% …"} ]}
  ```
- **Keyless, `search_depth: "lite"`:** 200 in 2.18 s, `ratelimit-limit: 50`, `entity_type: "OrganicResult"`. Result 1 was the official https://www.newyorkfed.org/markets/reference-rates/sofr, but its snippet has no number.
- **Keyless, `include_domains: ["newyorkfed.org"], time_range: "week"`:** 200 in 1.14 s, 3 results. All were speeches or PDFs, not the rate.
- **The first keyless test call** (`{"query":"test","max_results":1,"search_depth":"lite"}`) took 11.0 s (cold) and returned `ratelimit-limit: 50`.
- **Conclusion:** search snippets mix stale and third-party numbers. Use Search only for discovery and narrative context.

### 4.2 Extract: SOFR (NY Fed Markets API)
**Working request** (keyless; with a valid key, add the Bearer header):
```bash
curl -X POST https://sdk.nimbleway.com/v2/extract -H 'Authorization: Bearer ***' -H 'Content-Type: application/json' \
  -d '{"url":"https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json","driver":"auto"}'
```
200 in 1.69 s (qd 1591 ms). Repeated: 3.36 s (qd 3238). `last/5.json`: 2.72 s. In the adapter run, the hash was identical. `metadata.driver` came back as `"vx6"`.
```json
{"url":"https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json","task_id":"af689a6d-e3db-449e-bd3b-3009c501e2a6","status":"success","status_code":200,
 "data":{"html":"{ \"refRates\": [ { \"effectiveDate\": \"2026-12-03\", \"type\": \"SOFR\" ,\"percentRate\": 3.93 ,\"percentPercentile1\": 3.86 ,\"percentPercentile25\": 3.91 ,\"percentPercentile75\": 3.99 ,\"percentPercentile99\": 4.02 ,\"volumeInBillions\": 3298 ,\"revisionIndicator\": \"\" } ] }"},
 "metadata":{"query_time":"2026-12-05T18:27:55.657Z","query_duration":1591,"response_parameters":{"input_url":"…"},"driver":"vx6"}}
```
- **Parsing needed:** `json.loads(data.html)["refRates"][0]`, then `percentRate`, `effectiveDate` and `revisionIndicator`. Byte-identical across fetches, so hash the raw text.
- **Cross-check:** a direct GET of the same URL (no Nimble) returned identical JSON in 0.27 s.
- **CSV fallback**, `{"url":"https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.csv","driver":"vx6"}`: 200 in 1.87 s. `data.html` is CSV with header `Effective Date,Rate Type,Rate (%),…` and row `12/03/2026,SOFR,3.93,3.86,3.91,3.99,4.02,3298,…`
- **Fails (reproducible):**

  | Request | Result |
  |-|-|
  | `{"url": <json>}` (default driver) | HTTP 500 after 119.4 s and 109.6 s. Body: `{"success":"false","task_id":"…","message":"can't download the query response - please try again"}` |
  | `{"url": <json>, "driver":"vx6"}` | HTTP 500 after 107.1 s |
  | `{"url": <json>, "driver":"vx6","render":false,"request_timeout":30000}` | HTTP 500 after 107.8 s and 108.3 s |
- **The HTML page https://www.newyorkfed.org/markets/reference-rates/sofr doesn't work either:**
  - `vx8` with `main_content` markdown: 22.4 s, only boilerplate text.
  - `vx8` with `full_page`: 7.6 s, 25.9K chars but **no rate value**. The table is filled client-side.
  - `vx8` with `network_capture` on `/api/rates/`: 24.9 s, `results: []`, `errorMessage: "Request reached timed out"`.

  Use the API URL, not the page.

### 4.3 Extract: Federal Reserve holidays (K.8)
```bash
curl -X POST https://sdk.nimbleway.com/v2/extract -H 'Authorization: Bearer ***' -H 'Content-Type: application/json' \
  -d '{"url":"https://www.federalreserve.gov/aboutthefed/k8.htm","driver":"vx6","formats":["markdown"]}'
```
- **Result:** 200 in 2.97 s (qd 1299 ms). Later runs: 1.75–1.96 s. Task id `6119f3b2-466c-439e-aa64-4ae0a6fbea00`.
- **Shape:** `data` has only `markdown` (29,336 chars). With `"render": true` also set, the response carried `warnings: ["render is ignored because driver is configured"]`.
- **Relevant slice (trimmed):**
```
### K.8 - Holidays Observed by the Federal Reserve System 2026-2030
For holidays falling on Saturday, Federal Reserve Banks and Branches will be open the preceding Friday; however, the Board of Governors will be closed. For holidays falling on Sunday, all Federal Reserve offices will be closed the following Monday. …
|     | ###### 2026 | ###### 2027 | ###### 2028 | ###### 2029 | ###### 2030 |
| --- | --- | --- | --- | --- | --- |
| New Year's Day | January 1 | January 1 | January 1\* | January 1 | January 1 |
| Juneteenth National Independence Day | June 19 | June 19\* | June 19 | June 19 | June 19 |
| Independence Day | July 4\* | July 4\*\* | July 4 | July 4 | July 4 |
| Veterans Day | November 11 | November 11 | November 11\* | November 11\*\* | November 11 |
| Christmas Day | December 25 | December 25\* | December 25 | December 25 | December 25 |
\* Saturday - the Federal Reserve Banks are open, but the Board of Governors is closed on July 3, 2026, …
\*\* Sunday - the Federal Reserve Banks and the Board of Governors are closed on July 5, 2027, and November 12, 2029.
Last Update: July 8, 2026
```
- **Parsing needed (local and deterministic):**
  - Take the pipe-table rows. The header gives the years, and each cell is `Month D` plus an optional `\*` or `\*\*`.
  - Apply the footnote rules: a Saturday holiday means **no Reserve Bank closure**, and a Sunday holiday means **closed the following Monday**.
  - Derive the weekday from the date and assert it matches the marker. The asserts passed live for all 55 cells.
  - Result: 50 Reserve Bank closure dates for 2026–2030, **exactly equal** to the backend's `fed_holidays_by_rule()`.
- **Hashing:** two fetches differed only in one line, `https://www.federalreserve.gov/cdn-cgi/l/email-protection#3d025f…` vs `#c9f6ab…`. **Hash the canonical parsed table**, not `data.markdown`.
- **Structured parser attempts:** `"parse": true` with a CSS/XPath `parser` returned 200 with `data.parsing: {}`. I tried 3 times:
  - the flat field map from the quickstart
  - the top-level `{"type":"schema","fields":{…}}` form
  - a trivial `title` selector

  Possibly unsupported in keyless mode. **Unverified with a key.** Local markdown parsing is simpler and deterministic anyway.

### 4.4 Other errors seen live
| Call | Status | Body (trimmed) |
|-|-|-|
| `POST /v2/search {}` (keyless) | 422 | `{"detail":[{"type":"missing","loc":["body","query"],"msg":"Field required",…}]}` (FastAPI-style) |
| `POST /v2/search {"query":"x","max_results":500}` | 422 | `…"msg":"Input should be less than or equal to 100"…` |
| `POST /v2/extract {"url":"notaurl"}` | 400 | `{"success":"false","task_id":"3bcb09dd-…","message":"nx_domain_error"}` |
| `GET /v2/agents` or `GET /v2/usage` (keyless) | 401 | `{"error":{"code":"KEYLESS_TOOL_NOT_AVAILABLE","type":"authentication","message":"This Nimble endpoint needs an API key; only Search and Extract work without one. …"}}` |
| Any endpoint with the provided key | 401 | `text/plain`: `unauthorized: API key validation failed: … {"message":"Invalid API key"}`, then `… body: cached rejection` |
| `Authorization: bearer <key>` (lowercase) | 401 | `unauthorized: no credentials provided` |
| `Authorization: Basic <key>` | 401 | `unauthorized: invalid basic auth encoding: illegal base64 data at input byte 28` |
| `Authorization: Basic b64(<key>:)` | 401 | `unauthorized: basic auth validation failed: … {"message":"Invalid credentials"}` |

**Note on content types:** 401s are `text/plain`. Extract failures (400/500) are JSON `{"success":"false", "task_id", "message"}` with **no** `status` field. Successes have `status:"success"` and `status_code` (upstream HTTP). Check both.

---

## 5. Fit for Rewind's treasury and recovery path

| Need | Can Nimble deliver it reliably? | Minimal robust request | Parsing |
|-|-|-|-|
| (i) SOFR as cost of capital for Strategy C float cost | **Yes, verified.** Use the official NY Fed API through Extract | `{"url":"https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json","driver":"auto"}`, timeout 45 s. On failure, `{"url":".../last/1.csv","driver":"vx6"}` | `json.loads(data.html)["refRates"][0]`, so `sofr_bps = round(percentRate*100)`. Today that is **393 bps**, effective 2026-12-03 |
| (ii) Fed holiday calendar for rolling settlement dates | **Yes, verified.** K.8 gives 5 years in one call | `{"url":"https://www.federalreserve.gov/aboutthefed/k8.htm","driver":"vx6","formats":["markdown"]}` | Local pipe-table parse, Saturday/Sunday footnote rules, and a cross-check against `fed_holidays_by_rule` |

**Domain notes for the simulator:**
- SOFR for business day T is published around 8:00 a.m. ET on T+1. On Saturday 2026-12-05 the latest is the 2026-12-03 rate; Friday 12-04's rate publishes Monday 12-07.
- Pin `effective_date` and pick the latest `effectiveDate <= as_of`.
- `revisionIndicator` is `""` unless the rate was revised.
- The simulator's LOCAL default is 500 bps. Live today is 393 bps, so float costs will drop about 21% versus LOCAL.
- Saturday holidays do **not** close Reserve Banks. Examples: 2026-07-03, 2027-12-24 and 2027-12-31 are open.
  - Rolling a settlement on Sat 2027-07-03 goes to Tue 2027-07-06, because Mon 07-05 is the observed Independence Day.
  - Fri 2026-12-25 rolls to Mon 2026-12-28.
  - These were verified with the sketch.
- K.8 covers the Board and Reserve Bank closures. FedACH/Fedwire operating days are documented at https://www.frbservices.org/about/holiday-schedules, which I did **not** probe.

**Is something else in Nimble a better fit?**
- For these two numbers, no: Extract on the official source is the cheapest ($1/1K on paid) and most deterministic option.
- An Agent run (`effort: low`, `output_schema: {sofr_pct, effective_date}`) would return a cited answer in 10–30 s for $0.025. But it is LLM-synthesised and nondeterministic, and it creates a persistent agent resource. That's wrong for a pinned simulation input. Docs only; it needs a key.
- Where Nimble Search does add value for a finance-ops recovery agent is **narrative context**, not pinned numbers. For example, `focus:"news"`, `time_range:"week"`, query "SOFR month-end funding stress". The live search surfaced a 2026-12-05 article on SOFR topping 4% at month-end. It can be attached as cited context for the explanation, never as a simulator input.

**Honest alternative:** both sources are public and keyless at the origin. A direct `httpx.get` to the NY Fed API took 0.27 s against about 1.7 s through Nimble. Nimble adds provenance and a uniform fetch layer, plus resilience to bot-blocking (not needed for these two .gov hosts). Keep a direct-fetch or LOCAL fallback either way.

---

## 6. Rate limits and pricing (docs only)
- **Paid defaults:** Extract drivers vx6/vx8/vx10 at 83 QPS (5,000 QPM) per key. Search at 10 QPS per account. Responses carry `ratelimit-limit`, `ratelimit-remaining`, `x-nimble-request-id` and `x-task-id`. 429 comes with `Retry-After`. (https://docs.nimbleway.com/nimble-sdk/admin/rate-limits.md)
- **Free plan** (since Nov 2026):
  - 5,000 API calls a month across Search, Extract, Templates, Map and Crawl, plus 30 Agent runs.
  - Resets on the 1st at 00:00 UTC.
  - Hard stop with `402`, no charges. Lower rate limits.
- **Keyless:** a daily free limit, number not documented. Observed headers: Search `ratelimit-limit` 30 (standard) or 50 (lite); Extract 5000.
- **Pay-as-you-go** (https://docs.nimbleway.com/nimble-sdk/admin/pricing.md):
  - Extract: $1.00/1K URLs. The `max` driver: $2.50/1K.
  - File parsing: light $2.50/1K pages, pro $7.50/1K pages.
  - Extract Templates: $3/1K.
  - Search: lite $1.10/1K, standard $5.00/1K. `full_content` adds $1/1K.
  - Agents: low $0.025, medium $0.10, high $0.50, x-high $2.00 per task.
  - Only successful requests are charged.
- **Rewind's usage:** 2 Extract calls per snapshot refresh (cache with `MARKET_CONTEXT_TTL_HOURS=12`). That is well under 100 calls a month.

---

## 7. Integration sketch (sync httpx, matches `MarketDataProvider.fetch(as_of)`)
The full runnable version is `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/nimble_adapter_sketch.py`. It ran live with the real `.env.live` key: it got a 401, fell back to keyless, and returned `sofr_bps=393` and 19 closures for 2026–2027 in 5.3 s, with mode `LIVE-KEYLESS`. I also ran the code block below exactly as printed, plus a one-line `MarketDataError` stub: 4.8 s, same SOFR hash, and `roll_following(2027-07-03)` returned 2027-07-06.

```python
import csv, hashlib, io, json, re, time
from datetime import date, datetime, timedelta, timezone
import httpx

BASE = "https://sdk.nimbleway.com/v2"
SOFR_JSON = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json"
SOFR_CSV = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.csv"
K8 = "https://www.federalreserve.gov/aboutthefed/k8.htm"
MONTHS = {m: i for i, m in enumerate("January February March April May June July August September October November December".split(), 1)}
sha = lambda s: "sha256:" + hashlib.sha256(s.encode()).hexdigest()
now = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")

class NimbleMarketData:                      # (subclass MarketDataProvider in the real file)
    name, mode = "nimble-market-data", "LIVE"
    def __init__(self, settings, allow_keyless_fallback=True):
        self.key = settings.nimble_api_key or ""
        self.base = (settings.nimble_base_url or BASE).rstrip("/")
        self.auth = "key" if self.key else "keyless"
        self.allow_keyless = allow_keyless_fallback
        self.http = httpx.Client(timeout=settings.nimble_timeout_s)   # 45 s: cuts off the ~108 s 500s

    def _extract(self, payload):
        h = {"Content-Type": "application/json"}
        if self.auth == "key":
            h["Authorization"] = f"Bearer {self.key}"                # "Bearer" is case-sensitive
        r = self.http.post(f"{self.base}/extract", json=payload, headers=h)
        if r.status_code == 401 and self.auth == "key" and self.allow_keyless:
            self.auth = "keyless-after-401"; return self._extract(payload)   # label it, don't hide it
        if r.status_code != 200:
            raise MarketDataError(f"HTTP {r.status_code}: {r.text[:160]}")
        b = r.json()
        if b.get("status") != "success" or b.get("status_code") != 200:
            raise MarketDataError(f"status={b.get('status')} upstream={b.get('status_code')}")
        return b

    def _sofr(self):
        try:
            b = self._extract({"url": SOFR_JSON, "driver": "auto"})  # vx6/default -> 500 after ~108 s
            raw = b["data"]["html"]; row = json.loads(raw)["refRates"][0]
            pct, eff, url = float(row["percentRate"]), row["effectiveDate"], SOFR_JSON
        except (MarketDataError, httpx.HTTPError, KeyError, ValueError, IndexError):
            b = self._extract({"url": SOFR_CSV, "driver": "vx6"})
            raw = b["data"]["html"]; row = next(csv.DictReader(io.StringIO(raw)))
            m, d, y = row["Effective Date"].split("/")
            pct, eff, url = float(row["Rate (%)"]), f"{y}-{m}-{d}", SOFR_CSV
        return int(round(pct * 100)), eff, {"kind": "sofr", "url": url, "fetched_at": now(), "content_hash": sha(raw),
                                            "value": pct, "effective_date": eff, "nimble_task_id": b["task_id"]}

    def _holidays(self, years):
        b = self._extract({"url": K8, "driver": "vx6", "formats": ["markdown"]})
        rows = [l.strip() for l in b["data"]["markdown"].splitlines() if l.strip().startswith("|")]
        yrs = [int(y) for y in re.findall(r"\b(20\d\d)\b", next(l for l in rows if re.search(r"\b20\d\d\b", l)))]
        hol = []
        for l in rows:
            cells = [c.strip() for c in l.strip("|").split("|")]
            if len(cells) != len(yrs) + 1 or not cells[0] or set(cells[0]) <= {"-", " "} or "20" in cells[1][:4]:
                continue
            for y, cell in zip(yrs, cells[1:]):
                if (m := re.match(r"([A-Za-z]+)\s+(\d{1,2})", cell)):
                    hol.append((cells[0], date(y, MONTHS[m.group(1)], int(m.group(2)))))
        if len(hol) < 10 * len(yrs):
            raise MarketDataError("K.8 table not found")
        closed = set()
        for _, d in hol:
            if d.weekday() == 5: continue                              # Saturday: Reserve Banks open
            closed.add(d + timedelta(days=1) if d.weekday() == 6 else d)  # Sunday -> Monday
        canonical = json.dumps(sorted((n, d.isoformat()) for n, d in hol))
        out = sorted(x.isoformat() for x in closed if x.year in years)
        return out, {"kind": "fed_holidays", "url": K8, "fetched_at": now(),
                     "content_hash": sha(canonical),                  # raw markdown hash is unstable
                     "nimble_task_id": b["task_id"]}

    def fetch(self, as_of: str) -> dict:
        y = int(as_of[:4]); t0 = time.perf_counter()
        bps, eff, s1 = self._sofr()
        hol, s2 = self._holidays({y, y + 1})
        return {"sofr_bps": bps, "sofr_effective_date": eff, "fed_holidays": hol, "sources": [s1, s2],
                "provider": self.name, "mode": "LIVE" if self.auth == "key" else "LIVE-KEYLESS",
                "detail": f"Nimble /v2/extract ({self.auth}) {time.perf_counter() - t0:.1f}s"}

    def health_check(self) -> dict:   # GET /v2/usage is auth-only (no Search/Extract consumed)
        r = self.http.get(f"{self.base}/usage", headers={"Authorization": f"Bearer {self.key}"} if self.key else {})
        return {"name": self.name, "mode": "LIVE" if r.status_code == 200 else "DEGRADED",
                "target": self.base, "detail": "key valid" if r.status_code == 200 else f"HTTP {r.status_code}"}

def roll_following(d: date, closures: set[str]) -> date:
    while d.weekday() >= 5 or d.isoformat() in closures:
        d += timedelta(days=1)
    return d
```
**Extra hardening:**
- Cross-check `fed_holidays` against `fed_holidays_by_rule()` and write any diff into `detail`. Today the diff is empty.
- Reject a SOFR value outside 0–20%.
- On any `MarketDataError`, fall back to `LocalMarketData` with an honest `detail`.

---

## 8. Mismatches with the current backend wiring (read-only review; I edited nothing)
1. **`providers._build_market` returns LOCAL when `nimble_api_key` is empty.** But Nimble Search and Extract work keyless (verified). And the configured key is invalid, so with it set, every call will 401.
   - The adapter must handle a 401 by either falling back to LOCAL or, if the team accepts it, degrading to keyless with `mode: "LIVE-KEYLESS"`.
   - Don't assume a set key is a working key. `health_check` via `GET /v2/usage` detects this cheaply.
2. **`nimble_base_url` defaults to `""`.** It should default to `https://sdk.nimbleway.com/v2`.
3. **`backend/app/integrations/nimble_adapter.py` (class `NimbleMarketData`) doesn't exist yet.** `providers.py` imports it lazily and falls back to LOCAL on ImportError.
4. **The contract is sync** (`fetch(as_of)`), so use `httpx.Client`, not `AsyncClient`. Run it off the event loop, or wrap it with `.aio`-style threading if it's called from async routes.
5. **The contract has no slot for `content_hash` / `fetched_at`.** The sketch puts them inside each `sources[]` entry. Make sure the snapshot code copies `sources` verbatim.
6. **`nimble_timeout_s=45` is right.** It must stay below about 100 s, because the failing driver configurations hang for 107–120 s server-side before returning 500.

---

## 9. Resources created and deleted
- **None.** Search and Extract are stateless.
- I did **not** create Agents (they need a key, and runs create persistent `wsa_…` agents), Templates, Crawls or batch jobs.
- Nimble logs each keyless request as a task (IDs listed above). These are not account resources and can't be deleted via the API.
- Call count: about 13 auth or 401 calls with or without the key (including 2 `health_check` runs), and about 31 keyless Search/Extract/validation calls (including 2 end-to-end runs of the §7 snippet).
- Nothing was installed into the venv.

## 10. Sources
- https://docs.nimbleway.com/api-reference/introduction.md (base URL, Bearer auth, codes, async)
- https://docs.nimbleway.com/api-reference/openapi.json (paths, `BearerAuth`, `SearchRequest`, `ExtractPayload`, agent run schemas)
- https://docs.nimbleway.com/api-reference/search/search.md, https://docs.nimbleway.com/api-reference/extract/extract.md
- https://docs.nimbleway.com/nimble-sdk/web-tools/extract/features/parsing-schema.md, https://docs.nimbleway.com/nimble-sdk/web-tools/extract/features/formats.md
- https://docs.nimbleway.com/nimble-sdk/admin/rate-limits.md, https://docs.nimbleway.com/nimble-sdk/admin/pricing.md
- https://docs.nimbleway.com/changelog/release-notes.md (free plan Nov 2026, `max` driver, file parsing, `include_answer` removed, v2 in Jul 2026)
- https://docs.nimbleway.com/nimble-sdk/sdks/python.md, https://pypi.org/pypi/nimble_python/json (1.6.0)
- https://docs.nimbleway.com/nimble-sdk/web-search-agents/quickstart.md, https://docs.nimbleway.com/nimble-sdk/web-search-agents/choosing-the-right-tool.md
- https://raw.githubusercontent.com/Nimbleway/agent-skills/main/AUTH.md (key handling, 401 semantics, MCP OAuth)
- https://docs.nimbleway.com/llms-full.txt (keyless free usage, governance table)
- Data sources: https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json, https://www.federalreserve.gov/aboutthefed/k8.htm

## Reviewer corrections

Independent re-check on 2026-12-05 with fresh live calls (scripts in `/private/tmp/claude-501/s/568551962225/scratchpad/live/nimble/review/`). **No factual errors found** in the sections above. Re-confirmed live: the key is rejected (`GET /v2/usage` returned 401 `Invalid API key`, then `cached rejection` on `/v2/extract`); keyless SOFR extract with `driver:"auto"` returned 200 in 1.2 s, 3.93% effective 2026-12-03, `metadata.driver` = `vx6`, byte-identical to a direct NY Fed fetch; the §7 code block, run as printed, returned mode `LIVE-KEYLESS`, 393 bps, and K.8 closures for 2026–2030 equal to `fed_holidays_by_rule()` (50 vs 50, empty diff).

Omissions in the §7 sketch that would break a production adapter:
1. **K.8 only covers 2026–2030, and the sketch fails silently outside it.** `fetch("2031-01-15")` returned `fed_holidays: []` with no error. `fetch("2030-…")` returns only 2030 (2031 is missing). Fix: for any year in `{y, y+1}` that is missing from the K.8 header, fill it from `fed_holidays_by_rule()` and say so in `detail`, or raise `MarketDataError`.
2. **`as_of` is ignored for SOFR.** The sketch always pins `last/1` (the latest rate), even though §5 says to pick the latest `effectiveDate <= as_of`. For a historical `as_of` this pins a rate from the future. Use `.../sofr/search.json?startDate=…&endDate=…` (NY Fed API; not probed through Nimble), or `last/N` and filter.
3. **The worst-case latency is about 135 s, not 45 s.** The timeout applies per request: JSON, then the CSV fallback, then K.8, each up to 45 s. If `fetch` runs on a request path, add an overall deadline.
4. **`health_check` reports `DEGRADED` when no key is set**, even though keyless fetch works, because `/v2/usage` is not available keyless. The flip to `keyless-after-401` is also sticky for the life of the process and not thread-safe. Both are minor.
