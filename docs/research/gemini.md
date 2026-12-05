TECHNICAL BRIEF: google-genai (Python), researched 2026-12-05

How I checked: I installed the SDK into a throwaway venv at /private/tmp/claude-501/s/568551962225/scratchpad/research-genai/venv, read its source, and ran offline tests against a mock HTTP transport. I made no live API calls and used no API key, so any claim about how Google's server behaves is either from the docs or marked UNCONFIRMED.
In the citations below, `S` means /private/tmp/claude-501/s/568551962225/scratchpad/research-genai/venv/lib/python3.11/site-packages/google/genai.
The old ai.google.dev/gemini-api/docs/* URLs now return a 301 redirect to aistudio.google.com/docs/*. I read the `.md` versions of those pages.

**Policy change you should know about.** The docs index (https://aistudio.google.com/llms.txt) now says: "Use the Interactions API (`client.interactions`) as the default … `generateContent` is still supported for existing integrations, but is considered a legacy API." `generate_content` is still fully present and documented in SDK 3.7.0 (pages ending `?generate-content=true`), so everything below covers it. I did not check the exact kwargs of `client.interactions.create` in this SDK version (UNCONFIRMED). The docs show `model=`, `input=` and `response_format=`.

---

## 1. Version, install, python_requires
- **Latest version:** `google-genai==3.7.0`, released 2026-12-02 (PyPI JSON). Before it: 3.6.1 (2026-11-18) and 3.0.0 (2026-11-06).
- **python_requires:** `>=3.11`, so Python 3.11 is fine. Source: `google_genai-3.7.0.dist-info/METADATA`.
- **Install:** `pip install "google-genai==3.7.0"`
- **New dependency:** it pulls in `httpx2`, a fork of httpx by pydantic, and uses it as the default HTTP backend. You can force plain httpx with `GOOGLE_GENAI_HTTP_CLIENT=httpx` (`S/_api_client.py`, `_get_http_client_backend`).
- **Default API version changed:** for the Gemini Developer API it is now `v1`, not `v1beta` (`S/_api_client.py:157`, `GOOGLE_AI_API_DEFAULT_VERSION = 'v1'`).
  - https://aistudio.google.com/api-reference/api-versions.md confirms that Structured Output, Thinking and the Models API all work on v1.
  - Override if needed with `http_options={"api_version": "v1beta"}` or the env var `GOOGLE_GENAI_API_VERSION`.

## 2. Client creation, sync and async
**Key precedence:**
- `get_env_api_key()` returns `GOOGLE_API_KEY or GEMINI_API_KEY` (`S/_api_client.py:168-176`). So **GOOGLE_API_KEY wins** when both are set, and the SDK logs "Both GOOGLE_API_KEY and GEMINI_API_KEY are set. Using GOOGLE_API_KEY." (`S/_api_client.py:1335-1342`).
- With no key at all, the client raises `ValueError('No API key was provided…')`.
- The python-genai docs say the same: "if both are set, GOOGLE_API_KEY takes precedence."
- If you want GEMINI_API_KEY to win, pass the key explicitly:

```python
import os
from google import genai
from google.genai import types

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
# or: genai.Client()  -> implicit env lookup (GOOGLE_API_KEY preferred)

# sync
resp = client.models.generate_content(model="gemini-4-hydrogen", contents="Hello")
print(resp.text)

# async (client.aio exposes the same API; AsyncModels.generate_content is a coroutine fn)
resp = await client.aio.models.generate_content(model="gemini-4-hydrogen", contents="Hello")

# cleanup (Client.__enter__/__exit__, AsyncClient.__aenter__/__aexit__ exist; client.py:254, 659, 686)
client.close()
await client.aio.aclose()
# or: with genai.Client() as c: ...   /   async with genai.Client().aio as ac: ...
```

**Signature check:** `Models.generate_content(self, *, model: str, contents: ..., config: GenerateContentConfig | GenerateContentConfigDict | None = None) -> GenerateContentResponse` (confirmed with `inspect.signature`).

**FastAPI:** create one `genai.Client` in the lifespan handler. On shutdown, call `await client.aio.aclose()` and then `client.close()`.

## 3. Structured output with Pydantic

**Option A: what the current official docs use (recommended).** Source: https://aistudio.google.com/docs/structured-output.md?generate-content=true

```python
response = client.models.generate_content(
    model="gemini-4-hydrogen",
    contents=prompt,
    config={"response_mime_type": "application/json",
            "response_json_schema": Recipe.model_json_schema()},   # a dict
)
recipe = Recipe.model_validate_json(response.text)
```
- Here `response.parsed` is a **plain dict** (from `json.loads`), not your model (`S/types.py` `_from_response`, around lines 9340-9445; I confirmed this in a test). Validate it yourself with `Model.model_validate_json(response.text)`.
- You must pass the **dict** from `Model.model_json_schema()`. Passing the class itself fails at request time with `TypeError: Object of type ModelMetaclass is not JSON serializable`, because `t_json_schema` passes it through untouched (`S/_transformers.py:1456`; reproduced in a test).
- The schema is sent unchanged, so dict fields (`additionalProperties`), integer enums, `$defs`/`$ref` and `anyOf` all reach the server. Docs list the supported keywords as:
  - type: string/number/integer/boolean/object/array/null
  - title, description
  - properties, required, additionalProperties (bool or schema)
  - enum (strings and numbers), format (date-time/date/time)
  - minimum/maximum
  - items, prefixItems, minItems/maxItems
- The docs also say: "The model ignores unsupported properties", and very large or deeply nested schemas are rejected with `400 INVALID_ARGUMENT`.
- To keep schemas from being rejected, the docs advise fewer optional fields, smaller enums and simpler `anyOf`, plus short key names. Make recursive references optional.
- The docs' own examples use `Union[A, B]`, `Literal[...]`, `Optional[int]` and recursive `List["Employee"]` with this option.

**Option B: `response_schema=Model` (the SDK converts it to an OpenAPI-style Schema).**

```python
cfg = types.GenerateContentConfig(response_mime_type="application/json", response_schema=Model)
resp = client.models.generate_content(model=..., contents=..., config=cfg)
obj = resp.parsed   # Model instance, or None
```
- `resp.parsed` holds an instance of your model.
- **Watch out:** if validation fails (truncated or invalid JSON), `parsed` is silently `None`. The SDK swallows the ValueError (`S/types.py` `_from_response`). I confirmed this with a mock.

These conversion results come from my offline tests of `t_schema` (`S/_transformers.py:884-929`, plus `process_schema`). All of the errors are raised on the client, before any network call:

| Pydantic construct | `response_schema` (Gemini Developer API) |
|---|---|
| `dict[str, X]` field | **ValueError**: "additionalProperties is only supported in Gemini Enterprise Agent Platform mode … not in Gemini Developer API mode" (`_transformers.py:655`) |
| `Literal[1]` (single non-string value) | **ValueError**: "Literal values must be strings." (`_transformers.py:821`) |
| `Literal[1, 2]` | **pydantic ValidationError** on Schema: enum values must be strings |
| `Field(discriminator="kind")` | **ValidationError**: extra field `discriminator` not allowed |
| `tuple[int, str]` | **ValidationError**: `prefixItems` not allowed |
| `Union[int, str]`, `Union[ModelA, ModelB]` | OK, becomes `any_of` |
| `Optional[X] = None` | OK, becomes `nullable: true` |
| defaults (`b: int = 3`) | OK, sent as `default` (server-side use UNCONFIRMED) |
| `str` Enum, `Literal["x", "y"]`, `Literal["only"]` | OK, becomes a string `enum` |
| `list[list[int]]`, `list[Model]`, top-level `list[Model]` | OK |
| `ge/le` and `min_length/max_length/pattern` | OK on the client. The Interactions docs say minLength/maxLength are "not enforced"; minItems/maxItems are enforced |
| `extra="forbid"` (`additionalProperties: false`) | passes the client check (falsy); server acceptance UNCONFIRMED |
| recursive model | the recursion is cut to `items: {}`, so children lose their structure |
| date / datetime / Decimal | OK: format date / date-time; Decimal becomes `anyOf[number, string]` |

**Recommendation:** use Option A. It is the documented path and supports dict fields and int enums. Also avoid discriminated unions and tuples.

## 4. Model IDs (late 2026)
Sources: https://aistudio.google.com/docs/models.md, choosing-a-model.md, deprecations.md, and the model cards.

**Gemini 4** (model cards for Hydrogen, Neon and Carbon list "Stable"; no Gemini 4 shutdown dates announced except Argon):

| Model | Positioning | Price per 1M tokens (in / out) | Thinking levels | Access |
|---|---|---|---|---|
| `gemini-4-hydrogen` | "Fast"; recommended upgrade from 3.8 Flash, i.e. the flash tier; released 2026-11-12 | $1.50 / $7.50 | low, medium, high (default), xhigh | free and paid tier |
| `gemini-4-neon` | "Moderate" | $3 / $15 | low, medium, high (default), xhigh | paid tier only |
| `gemini-4-carbon` | strongest, "Deliberate" | $4 / $20 | low, medium (default), high | paid tier only |

- `gemini-4-argon` is deprecated and routes to `gemini-4-carbon` from 2026-12-15. Do not use it.

**Flash tier:**
- `gemini-4-hydrogen` (current recommendation)
- Older stable options: `gemini-3.8-flash`, `gemini-3.6-flash`
- `gemini-3-flash-preview` is preview only
- `gemini-2.5-flash` is deprecated and auto-routes to `gemini-3.5-flash-lite`

**Flash-Lite tier:**
- `gemini-3.5-flash-lite`: stable, "Fastest", $0.30 / $2.50, thinking levels minimal (default)/low/medium/high
- `gemini-3.1-flash-lite`: stable, shuts down 2027-05-07
- `gemini-2.5-flash-lite`: served only to past users

**Pro tier:**
- No stable `*-pro` model. `gemini-3.1-pro-preview` is preview, and the docs recommend upgrading it to `gemini-4-neon` or `gemini-4-carbon`.
- `gemini-2.5-pro` is deprecated and routes to `gemini-3.8-flash`.

**Alias:** `gemini-flash-latest` appears as the "latest" alias example. What it points to today is UNCONFIRMED.

**All of these support Structured Outputs** per the structured-output page's model table: Gemini 4 Carbon/Argon/Neon/Hydrogen, 3.8 Flash, 3.6 Flash, 3.5 Flash-Lite, 3.1 Flash-Lite, 3.1 Pro Preview.

**Recommended default:**
- `GEMINI_MODEL=gemini-4-hydrogen`: stable, on the free tier, the docs' "default general-purpose model".
- Low-latency alternative: `gemini-3.5-flash-lite`. The docs recommend it for "structured JSON extraction at scale" and "sub-second latency targets".

**Hydrogen and other Gemini 4 caveats** (whats-new-gemini-4-hydrogen.md?generate-content=true):
- Remove `temperature`, `top_p`, `top_k` and `candidate_count`. In-range values are ignored; out-of-range values return 400.
- Explicit context caching is not supported.
- `thinking_level="minimal"` returns an error.

**Listing models** (confirmed signatures; offline capture shows `GET /v1/models?pageSize=50`):

```python
for m in client.models.list(config={"page_size": 50}):          # Pager[types.Model]; query_base defaults True
    if "generateContent" in (m.supported_actions or []):        # mapped from REST supportedGenerationMethods (models.py:2951)
        print(m.name, m.input_token_limit, m.output_token_limit, m.thinking)
# async:
async for m in await client.aio.models.list(config={"page_size": 50}): ...
```
`types.Model` fields: name, display_name, description, version, input_token_limit, output_token_limit, supported_actions, temperature, max_temperature, top_p, top_k, thinking, and others.

## 5. Timeouts, retries, errors
**Timeouts:**
- `types.HttpOptions(timeout=<int milliseconds>)`. The SDK divides by 1000 (`S/_api_client.py:384`) and also sends an `X-Server-Timeout` header (I captured 12 for `timeout=12_000`).
- **The default is no timeout.** httpx client args get `timeout=None` (`_api_client.py:1731`).
- The timeout applies **per attempt**.

**Retries:**
- **The default is no retry.** `retry_args(None)` means `stop_after_attempt(1)` (`_api_client.py:801-812`).
- To enable it, set `HttpOptions(retry_options=types.HttpRetryOptions(...))`. Fields:
  - `attempts`: includes the first call; default 5
  - `initial_delay`: default 1.0 s
  - `max_delay`: default 60 s
  - `exp_base`: default 2
  - `jitter`: default 1
  - `http_status_codes`: default (408, 429, 500, 502, 503, 504)
- It retries `APIError` with those codes plus httpx/httpx2 `TimeoutException` and `ConnectError` (`_api_client.py:777-840`, tenacity, `reraise=True`).
- The same options can be set per request via `GenerateContentConfig(http_options=...)` (`_api_client.py:2156`).
- Mock tests: a 503 was retried until success; a 400 was not retried.

**Errors** (`S/errors.py`):
- `APIError(Exception)` has `.code` (int HTTP status), `.status` (e.g. "UNAVAILABLE"), `.message`, `.details` and `.response`.
- `ClientError(APIError)` covers 4xx; `ServerError(APIError)` covers 5xx (`errors.py:215-218, 308-315`).
- A timeout raises `httpx2.ReadTimeout`, a subclass of `httpx2.TimeoutException`. It is **not** an APIError.
- Docs (api-errors.md?generate-content=true):
  - 429 RESOURCE_EXHAUSTED: rate limit, worth retrying.
  - **402 RESOURCE_EXHAUSTED: prepay credits used up. "Don't retry."** It is not in the default retry list, which is correct.
  - 503 UNAVAILABLE: overloaded.
  - 504 DEADLINE_EXCEEDED: raise the timeout.
  - 400 INVALID_ARGUMENT: also returned for schemas that are too complex.

## 6. Cheap health check
`await client.aio.models.get(model=GEMINI_MODEL)`: this is `GET /v1/models/{model}` (captured offline). It spends no tokens and checks both the key and the model ID; a bad model ID raises `ClientError` 404. The signature is `Models.get(*, model: str, config=None) -> types.Model`.
An alternative is `client.models.count_tokens(model=..., contents="ping")`, which is `POST …:countTokens`.

## 7. Thinking (thinking.md?generate-content=true)
- `types.ThinkingConfig` fields: `include_thoughts`, `thinking_budget` (int), `thinking_level` (`ThinkingLevel`: MINIMAL/LOW/MEDIUM/HIGH/XHIGH). Lowercase strings are accepted; `"low"` is sent as `"LOW"`.
- **Gemini 4 thinking cannot be disabled.** Use `thinking_level="low"` for "Fewest tokens, lowest latency". Hydrogen defaults to `high`.
- `thinking_budget` is deprecated on Gemini 4: alone, it maps to the nearest level and returns a warning. **Sending both `thinking_budget` and `thinking_level` returns 400.**
- `"minimal"` is supported only on 3.6 Flash, 3.5/3.1 Flash-Lite and 3-flash-preview; it is rejected on Gemini 4 and 3.8 Flash.
- **`"low"` is the one level every current Gemini 4 and 3.x text model accepts**, so it is the safe default when `GEMINI_MODEL` is configurable.
- 2.5 models do not support `thinking_level`; use `thinking_budget=0` there (Flash-Lite 2.5 default is no thinking).
- `max_output_tokens` includes thinking tokens. Docs warn that small caps cause `MAX_TOKENS` with truncated or empty output; lower `thinking_level` instead.

```python
config=types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_level="low"))
```

## Complete minimal snippet (bounded retries)
I tested this against a mock transport. The sequence was 503 (retried by the SDK), then truncated JSON with MAX_TOKENS (re-asked by the app), then valid JSON, and it returned a validated model with a `dict[str, str]` field. The file is /private/tmp/claude-501/s/568551962225/scratchpad/research-genai/scripts/rewind_llm.py

```python
from __future__ import annotations
import asyncio, logging, os
from typing import TypeVar
from pydantic import BaseModel, ValidationError
from google import genai
from google.genai import errors, types

log = logging.getLogger("rewind.llm")
T = TypeVar("T", bound=BaseModel)

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "low")
GEMINI_TIMEOUT_MS = int(os.getenv("GEMINI_TIMEOUT_MS", "30000"))   # per HTTP attempt
GEMINI_HTTP_ATTEMPTS = int(os.getenv("GEMINI_HTTP_ATTEMPTS", "3"))  # SDK-level, incl. first try
GEMINI_PARSE_ATTEMPTS = int(os.getenv("GEMINI_PARSE_ATTEMPTS", "2"))

_NET_ERRORS: tuple[type[BaseException], ...] = ()
for _mod in ("httpx2", "httpx"):
    try:
        _m = __import__(_mod); _NET_ERRORS += (_m.TimeoutException, _m.TransportError)
    except ImportError:
        pass

class LLMError(RuntimeError): ...

def make_client(api_key: str | None = None) -> genai.Client:
    key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key:
        raise LLMError("GEMINI_API_KEY is not set")
    return genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=GEMINI_TIMEOUT_MS,
        retry_options=types.HttpRetryOptions(attempts=GEMINI_HTTP_ATTEMPTS, initial_delay=1.0,
            max_delay=8.0, exp_base=2.0, jitter=0.5, http_status_codes=[408, 429, 500, 502, 503, 504])))

def _thinking(model: str) -> types.ThinkingConfig:
    if model.startswith("gemini-2."):
        return types.ThinkingConfig(thinking_budget=0)
    return types.ThinkingConfig(thinking_level=GEMINI_THINKING_LEVEL)

def _config(schema: type[BaseModel], model: str, system: str | None) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_json_schema=schema.model_json_schema(),   # dict, not the class
        thinking_config=_thinking(model))                  # no temperature on Gemini 4

def _validate(resp: types.GenerateContentResponse, schema: type[T]) -> T:
    text = resp.text
    if not text:
        fr = resp.candidates[0].finish_reason if resp.candidates else None
        raise ValueError(f"empty response (finish_reason={fr}, prompt_feedback={resp.prompt_feedback})")
    return schema.model_validate_json(text)

async def agenerate_structured(client: genai.Client, prompt: str, schema: type[T], *,
                               model: str = GEMINI_MODEL, system: str | None = None,
                               deadline_s: float = 90.0) -> T:
    cfg = _config(schema, model, system)
    last: Exception | None = None
    async def _attempts() -> T:
        nonlocal last
        for attempt in range(1, GEMINI_PARSE_ATTEMPTS + 1):
            try:
                resp = await client.aio.models.generate_content(model=model, contents=prompt, config=cfg)
                return _validate(resp, schema)
            except (ValidationError, ValueError) as e:       # truncated/invalid/blocked -> re-ask
                last = e; log.warning("structured parse failed (attempt %d): %s", attempt, e)
            except errors.ClientError as e:                  # 4xx (429 already retried by SDK)
                raise LLMError(f"Gemini client error {e.code} {e.status}: {e.message}") from e
            except errors.APIError as e:                     # 5xx after SDK retries
                raise LLMError(f"Gemini server error {e.code} {e.status}: {e.message}") from e
            except _NET_ERRORS as e:                         # timeout/connection after SDK retries
                raise LLMError(f"Gemini network error: {type(e).__name__}: {e}") from e
        raise LLMError(f"no valid {schema.__name__} after {GEMINI_PARSE_ATTEMPTS} attempts: {last}")
    try:
        return await asyncio.wait_for(_attempts(), timeout=deadline_s)
    except asyncio.TimeoutError as e:
        raise LLMError(f"Gemini call exceeded {deadline_s}s") from e

async def health_check(client: genai.Client, model: str = GEMINI_MODEL) -> dict:
    m = await client.aio.models.get(model=model)   # GET models/{model}, no tokens
    return {"ok": True, "model": m.name, "input_token_limit": m.input_token_limit,
            "output_token_limit": m.output_token_limit}
```
Worst-case latency is roughly PARSE_ATTEMPTS × HTTP_ATTEMPTS × timeout plus backoff, so the `asyncio.wait_for` deadline is what keeps it bounded.

## UNCONFIRMED (needs a live key to verify)
- Live server acceptance of `default`, `additionalProperties:false` or `title` via `response_schema`.
- The SDK sends `thinkingConfig: {"thinking_level": "LOW"}` with a snake_case inner key (captured). This is the SDK's own encoding and should be fine, but I did not check it live.
- What `gemini-flash-latest` currently resolves to.
- The exact `client.interactions.create` kwargs in 3.7.0.
- Actual latency numbers.

**Test scripts** (all in /private/tmp/claude-501/s/568551962225/scratchpad/research-genai/scripts/):
- schema_test.py
- capture.py, capture2.py, capture3.py
- mock_retry.py
- test_rewind_llm.py

**Downloaded docs:** /private/tmp/claude-501/s/568551962225/scratchpad/research-genai/dl/ (so_gc.md, thinking_gc.md, choosing.md, models.txt, deprecations.md, errors_gc.md, apiversions.md, hydrogen.md, flashlite35.md, wn_hydrogen_gc.md)