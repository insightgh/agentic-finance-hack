# Brief: local MongoDB replica set and PyMongo for Rewind (checked 2026-12-05)

**How this was checked:**
- PyMongo, mongomock, pymongo-inmemory and FastAPI were installed in a throwaway venv at `/private/tmp/claude-501/s/568551962225/scratchpad/research-pymongo`. Method signatures were read with `inspect` and from the package source.
- Download URLs were checked with `curl -sI`.
- Docs come from mongodb.com/docs (the `.md` versions).
- **No mongod binary was downloaded and nothing ran against a live server.** Server-side behaviour below is cited from docs or server source. The snippets compile, and the parts mongomock can run were run against mongomock.
- Nothing was written to the project folder.

Snippet files:
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-snippets/mongo_up.sh`
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-snippets/rewind_db.py`
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-snippets/rewind_app.py`
- `/private/tmp/claude-501/s/568551962225/scratchpad/research-snippets/check_mongomock.py`

---
## 1. Getting a mongod binary — recommendation: (b) the official tarball, project-local

**Facts checked:**
- The download page lists Community 9.0.8 as "current", plus 8.3.17, 8.2.12, 8.0.38 and 7.0.48.
- `https://downloads.mongodb.org/current.json` gives this for macOS arm64 8.0.38:
  - URL: `https://fastdl.mongodb.org/osx/mongodb-macos-arm64-8.0.38.tgz`
  - sha256: `5c372533187a7789b6b2f4d7856f0651557dfbed572dbe5f4c23f43578fc74df`
- `curl -sI` on that URL returns `HTTP/2 200`, application/gzip, content-length 81861720 (about 82 MB).
- 9.0.8 arm64 also returns 200, but is about 180 MB.
- URL pattern: `https://fastdl.mongodb.org/osx/mongodb-macos-arm64-<X.Y.Z>.tgz`.
- Supported platforms page: "macOS 15+ arm64" is supported for 9.x, 8.x and 7.x.

**Why not the other two options:**
- **(a) Homebrew** — `brew tap mongodb/brew && brew install mongodb-community`:
  - The formula in mongodb/homebrew-brew is now **9.0.8**. 8.0.38 needs `mongodb-community@8.0`.
  - It pulls `mongosh` (which depends on brew `node`, not installed here) and `mongodb-database-tools` as recommended dependencies. That is a heavier install.
  - Its `brew services` setup uses a fixed `$(brew --prefix)/var/mongodb` dbpath with no replSet.
  - Install time is UNCONFIRMED (not run).
- **(c) pymongo-inmemory 0.5.0 — not usable.** Its launch command (`pymongo_inmemory/mongod.py` L128-141) only passes `--dbpath --logpath --port --bind_ip [--storageEngine]`. There is no `--replSet`, so no transactions and no change streams.
- **(c) `npx mongodb-runner` 6.11.1 — works but is a weaker fit.** Its README documents `npx mongodb-runner start -t replset -- --port 27017` and `stop --all`, and it needs Node >= 20.19.5 and npm >= 11.6.0 (this machine has node 24.16.0 and npm 11.13.0).
  - By default it puts binaries under `~/.mongodb` and data under `/tmp`.
  - UNCONFIRMED: how many members the default replica set has.

**Commands** (run from the project root; add `.mongo/` to `.gitignore`):
```bash
#!/usr/bin/env bash
# scripts/mongo_up.sh — project-local MongoDB 8.0.38 single-node RS (rs0). No sudo, no brew.
set -euo pipefail
MONGO_VERSION="${MONGO_VERSION:-8.0.38}"
MONGO_SHA256="${MONGO_SHA256:-5c372533187a7789b6b2f4d7856f0651557dfbed572dbe5f4c23f43578fc74df}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; M="$ROOT/.mongo"
mkdir -p "$M/data" "$M/log"
if [ ! -x "$M/bin/mongod" ]; then
  curl -fL "https://fastdl.mongodb.org/osx/mongodb-macos-arm64-${MONGO_VERSION}.tgz" -o "$M/mongodb.tgz"
  echo "${MONGO_SHA256}  $M/mongodb.tgz" | shasum -a 256 -c -
  tar -xzf "$M/mongodb.tgz" -C "$M" --strip-components=1   # tarball has bin/ under one top dir (top-dir name UNCONFIRMED)
  rm -f "$M/mongodb.tgz"
  xattr -dr com.apple.quarantine "$M" 2>/dev/null || true  # harmless if no quarantine attr
fi
if [ -f "$M/mongod.pid" ] && kill -0 "$(cat "$M/mongod.pid")" 2>/dev/null; then echo "already running"; exit 0; fi
ulimit -n 64000 2>/dev/null || true   # mongod warns if open-files limit < 64000 (docs)
"$M/bin/mongod" --replSet rs0 --port 27017 --bind_ip localhost \
  --dbpath "$M/data" --logpath "$M/log/mongod.log" --logappend \
  --pidfilepath "$M/mongod.pid" --fork
```
- All flags appear in the mongod options docs (`--replSet --port --bind_ip --dbpath --logpath --logappend --pidfilepath --fork`).
- `--fork` needs `--logpath` or `--syslog`.
- **`mongod --shutdown` is Linux-only** per the docs. To stop on macOS, use `kill "$(cat .mongo/mongod.pid)"` or `client.admin.command("shutdown")`. Both are UNCONFIRMED: the exact exception the client raises when the socket drops was not tested.

**Replica-set init without mongosh** (equivalent of rs.initiate; idempotent; from `rewind_db.py`):
```python
import time
from pymongo import MongoClient
from pymongo.errors import OperationFailure

def ensure_replset(host="localhost:27017", rs_name="rs0", timeout_s=30.0):
    boot = MongoClient(f"mongodb://{host}/?directConnection=true", serverSelectionTimeoutMS=5000)
    try:
        boot.admin.command("replSetInitiate", {"_id": rs_name, "members": [{"_id": 0, "host": host}]})
    except OperationFailure as e:
        if e.code != 23:   # 23 = AlreadyInitialized (mongo src/mongo/base/error_codes.yml)
            raise
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if boot.admin.command("hello").get("isWritablePrimary"):
            boot.close(); return
        time.sleep(0.25)
    boot.close(); raise RuntimeError("no primary elected")
```
- `Database.command(command, value=1, ...)` sends `{command: value}`. Signature taken from the installed `pymongo/synchronous/database.py`.
- `directConnection=True` forces a standalone-style connection (MongoClient docstring), which is needed before the set exists.
- The member host is a hostname (`localhost`). The replSetInitiate docs say to prefer DNS names over IPs. Their 5.0 IP-only startup failure applies to split-horizon setups.
- `isWritablePrimary` is the key PyMongo reads (`pymongo/hello.py` L65).
- App URI after init: `mongodb://localhost:27017/?replicaSet=rs0`. Using `?directConnection=true` also works for a single node.

---
## 2. PyMongo

**Version and requirements:**
- Latest on PyPI is **pymongo 4.20.2**, uploaded 2026-11-25. The readthedocs changelog lists 4.20.1 (2026-11-19) as latest and 4.20.2 as "unreleased".
- Python 3.11+ has been required since 4.19 (changelog).
- `MIN_SUPPORTED_SERVER_VERSION = "4.4"` (`pymongo/common.py`).

**Signatures confirmed in the installed 4.20.2:**
```
MongoClient.start_session(self, causal_consistency=None, default_transaction_options=None, snapshot=False) -> ClientSession
ClientSession.with_transaction(self, callback: Callable[[ClientSession], _T], read_concern=None, write_concern=None, read_preference=None, max_commit_time_ms=None) -> _T
ClientSession.start_transaction(self, read_concern=None, write_concern=None, read_preference=None, max_commit_time_ms=None) -> ContextManager
ReadConcern(level=None); WriteConcern(w=None, wtimeout=None, j=None, fsync=None)
```

**`with_transaction` behaviour** (docstring and source, `pymongo/synchronous/client_session.py` L309-460):
- The callback may run more than once.
- On `TransientTransactionError` it retries the whole callback.
- On `UnknownTransactionCommitResult` it retries the commit.
- It stops retrying after a fixed **120 s** that cannot be configured.
- Any other exception aborts the transaction and is re-raised.
- The callback must not swallow command errors.

**Usage:**
```python
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from pymongo.read_preferences import ReadPreference
with client.start_session() as s:
    result = s.with_transaction(lambda s: do_work(s),
        read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
        read_preference=ReadPreference.PRIMARY)
```
- Every operation inside must pass `session=s`.
- Transaction read concerns allowed: `"local"`, `"majority"`, `"snapshot"`. Snapshot gives majority-committed snapshot reads only if the commit uses w:"majority" (docs/manual/core/transactions).
- Do not set a write concern on individual operations inside a transaction; the server returns an error.

**Server limits** (docs/manual/core/transactions-operations and production-considerations):
- Default lifetime is 60 s (`transactionLifetimeLimitSeconds`).
- Not allowed inside a transaction:
  - the `count` command (use `count_documents`, which goes through aggregate)
  - `listCollections` / `listIndexes`
  - explicit `create` / `createIndexes` under a non-"local" read concern
  - writes to capped collections, to `system.*`, or to the `admin`, `config` or `local` databases
  - aggregate stages `$out`, `$merge`, `$unionWith`, `$collStats`, `$currentOp`, `$indexStats`, `$listSessions`, `$listLocalSessions`, `$planCacheStats`
- Insert or upsert into a collection that does not exist yet creates it implicitly (4.4+), but create indexes at startup outside transactions.

**Async API:**
- `pymongo.AsyncMongoClient` became stable in **4.13.0** (2025-05-14). Changelog: "The asynchronous API is now stable and no longer in beta."
- Motor has been deprecated since 2025-05-14, reached end of life 2026-05-14, and gets critical fixes only until 2027-05-14 (mongodb/motor README).
- Async usage confirmed from the 4.20.2 source:
  - `AsyncMongoClient.start_session()` is a plain method, not a coroutine. Use `async with client.start_session() as s:`.
  - `await s.with_transaction(async_callback, ...)` is a coroutine.
  - Change streams: `async with await coll.watch(pipeline) as stream: async for ch in stream:`.
  - `await coll.aggregate(...)`.

**Recommendation: sync PyMongo in FastAPI `def` routes.**
- FastAPI runs sync routes in the anyio threadpool. The default limiter is `CapacityLimiter(40)` (anyio 4.16.0, `_backends/_asyncio.py` L3257).
- `MongoClient` is thread-safe; make one per process. `ClientSession` is not thread-safe; make one per request.
- Reasons: the `with_transaction` callback stays simple, mongomock is sync-only, and the whole team can use one API.
- Run the long-lived change stream on a dedicated daemon thread, not on a request worker, and bridge to SSE with `loop.call_soon_threadsafe`. See `rewind_app.py`.
- AsyncMongoClient is a valid alternative but rules out mongomock.

---
## 3. `$graphLookup` over the edges collection

Syntax per docs/manual/reference/operator/aggregation/graphLookup: `from, startWith, connectFromField, connectToField, as, maxDepth, depthField, restrictSearchWithMatch`.

**Semantics:**
- `maxDepth: 0` means non-recursive: only the direct edges.
- `depthField` is a NumberLong starting at 0.
- Results in `as` are **unordered**; the docs suggest `$sortArray`.
- `restrictSearchWithMatch` takes query-filter syntax with **literals only**. Aggregation expressions and `"$field"` references do not work.

**Restrictions:**
- `$graphLookup` "cannot" be used inside a transaction that targets a sharded collection. It is allowed in replica-set transactions, since it is not on the excluded-stage list.
- Sharded `from` collections are allowed since 5.1.
- Above 100 MB of memory it spills to disk, or errors if `allowDiskUse=false`.

Downstream walk from a node id, tenant-isolated (`$documents` needs 5.1+ and only works in a database-level `db.aggregate`):
```python
pipeline = [
  {"$documents": [{"start": start_node_id}]},
  {"$graphLookup": {
      "from": "edges", "startWith": "$start",
      "connectFromField": "to_node_id", "connectToField": "from_node_id",
      "as": "path", "maxDepth": max_depth, "depthField": "depth",
      "restrictSearchWithMatch": {"tenant_id": tenant_id},
      # add e.g. "relationship_type": {"$in": ["PAID","TRANSFERRED"]} to filter edge types
  }},
  {"$project": {"_id": 0, "edges": {"$sortArray": {"input": "$path", "sortBy": {"depth": 1}}}}},
]
edges = (list(db.aggregate(pipeline)) or [{"edges": []}])[0]["edges"]   # pass session=s inside a txn
```
- For an upstream walk, swap the fields: `connectFromField: "from_node_id"`, `connectToField: "to_node_id"`.
- Variant that also works on mongomock, which has no `db.aggregate` or `$documents`: start from a `nodes` collection with `db.nodes.aggregate([{"$match": {"tenant_id": t, "_id": start}}, {"$graphLookup": {... "startWith": "$_id" ...}}])`.
  - Verified on mongomock with A→B→C→A (a cycle), plus a tenant-t2 edge B→X. Result: `[('A','B',0),('B','C',1),('C','A',2)]`. The t2 edge was excluded and the walk ended.
  - With `maxDepth=0` the result is `[('A','B',0)]`.
- Suggested indexes: `edges(tenant_id, from_node_id)` and `edges(tenant_id, to_node_id)`. The `$graphLookup` page does not discuss indexes, so whether these speed up the recursive lookups is UNCONFIRMED.

---
## 4. Change streams

**Requirements and rules** (docs/manual/changestreams):
- Needs a replica set or sharded cluster, WiredTiger storage, and protocol version pv1.
- Pipeline stages allowed after the change stream: `$addFields`, `$match`, `$project`, `$replaceRoot`, `$replaceWith`, plus a few more per the docs.
- Do not modify or remove the event `_id`; it is the resume token.
- `resume_after` and `start_after` are mutually exclusive. Only `start_after` can resume after an invalidate event.
- Resume with the same pipeline and options that produced the token.

**API** (confirmed in 4.20.2):
- `Collection.watch(pipeline=None, full_document=None, resume_after=None, max_await_time_ms=None, batch_size=None, collation=None, start_at_operation_time=None, session=None, start_after=None, comment=None, full_document_before_change=None, show_expanded_events=None)`
- Stream members: `.resume_token`, `.try_next()`, `.alive`, `.next()`, `.close()`. It is also a context manager.
- The driver resumes automatically after resumable network errors.

```python
pipeline = [{"$match": {"operationType": "insert", "fullDocument.tenant_id": {"$exists": True}}}]
token = load_token()                      # None on first run
while not stop.is_set():
    try:
        with db.actions.watch(pipeline, resume_after=token, max_await_time_ms=1000) as stream:
            while not stop.is_set() and stream.alive:
                change = stream.try_next()            # None after one empty getMore
                if change is not None:
                    on_change(change)                 # change["fullDocument"], change["documentKey"]
                tok = stream.resume_token             # can advance even with no events
                if tok is not None and tok != token:
                    token = tok; save_token(tok)      # persist (e.g. db.stream_state upsert)
    except OperationFailure as e:
        if e.code in (280, 286):  # ChangeStreamFatalError / ChangeStreamHistoryLost -> token unusable
            token = None
        time.sleep(1)
    except PyMongoError:
        time.sleep(1)
```
- Insert events always carry `fullDocument`. For updates, pass `full_document="updateLookup"`.
- Change streams cannot open inside a transaction. Open them on their own thread or task.

---
## 5. Idempotency: unique partial index and DuplicateKeyError

```python
db.actions.create_index(
    [("tenant_id", 1), ("idempotency_key", 1)], name="uniq_tenant_idem", unique=True,
    partialFilterExpression={"idempotency_key": {"$type": "string"}})
```
- **Use `$type: "string"`, not `$exists: true`.** The `$exists` docs say `$exists: true` matches documents where the value is `null`, so null keys would collide.
- Operators allowed in a partial filter (docs/manual/core/index-partial): equality, `$exists: true`, `$gt/$gte/$lt/$lte`, `$type`, `$and`, `$or`, `$in`, `$geoWithin`, `$geoIntersects`.
- The unique constraint applies only to documents that match the filter.
- An index cannot be both partial and sparse, and `_id` cannot be partial.

**Error surface** (from 4.20.2 source):
- `pymongo/helpers_shared.py` maps codes 11000, 11001 and 12582 (L316) to `DuplicateKeyError`, and the last write error with code 11000 (L334) as well.
- Class hierarchy: `DuplicateKeyError -> WriteError -> OperationFailure -> PyMongoError`. `e.code == 11000`.
- The server attaches `keyPattern` and `keyValue` to the error document (mongo `src/mongo/db/storage/duplicate_key_error_info.cpp`); in PyMongo it is available as `e.details`.
- `insert_many` / `bulk_write` raise `BulkWriteError` instead; check `e.details["writeErrors"][i]["code"] == 11000`.

**Inside `with_transaction`:**
- A duplicate key error carries no `TransientTransactionError` label. The driver calls `abort_transaction()` and re-raises the original `DuplicateKeyError` (source L424-438; the convenient-API spec says "propagate the callback's error to the caller ... as is").
- So catch it **outside** the transaction:
```python
try:
    with client.start_session() as s:
        return s.with_transaction(txn_callback, **TXN_KW)
except DuplicateKeyError:
    existing = db.actions.find_one({"tenant_id": tenant_id, "idempotency_key": idem_key})
    return {"action_id": existing["_id"], "replayed": True}
```
- Never catch-and-continue inside the callback. The server may already have aborted the transaction, and the commit then fails with `NoSuchTransaction` (251).
- UNCONFIRMED: two concurrent inserts of the same key may first produce `WriteConflict` (112), which is transient and retried, and then 11000.

---
## 6. mongomock 4.3.0 (latest; released 2024-11-16, so it has been stale for two years)

Tested against pymongo 4.20.2:
- **No sessions or transactions.** `MongoClient.start_session()` raises `NotImplementedError('Mongomock does not support sessions yet')` (`mongomock/mongo_client.py` L180-182).
- Passing `session=` to any CRUD call raises `NotImplementedError`.
- `mongomock.ignore_feature('session')` makes `session=` kwargs be ignored, but `start_session()` still raises. You would need your own fake session plus a no-op transaction wrapper. Those writes are not atomic.
- **No change streams.** `coll.watch()` raises `TypeError`.
- **No `db.aggregate` or `$documents`** (raises `TypeError`).
- **Does work:**
  - collection-level `$graphLookup`, including `maxDepth`, `depthField` and `restrictSearchWithMatch` (verified)
  - unique plus `partialFilterExpression` through **`create_index(...)`**, raising `pymongo.errors.DuplicateKeyError` with code 11000 (verified)
- **Bug:** `create_indexes([IndexModel(..., partialFilterExpression=...)])` silently **drops** the partial filter (`mongomock/collection.py` L1623-1638). The index becomes fully unique and null keys collide. Use `create_index`.

**Verdict:**
- mongomock is viable only for unit tests of pure query or graph logic, behind a repository layer that skips transactions.
- Transaction, idempotency-race and change-stream tests need the real local rs0 started by `mongo_up.sh`.
- `pymongo-inmemory` cannot run a replica set, so it is not a fallback.

---
## UNCONFIRMED items
- Homebrew install time.
- Name of the tarball's top-level directory (`--strip-components=1` assumes one top-level dir).
- Exception raised when shutting down via the `shutdown` command.
- `mongodb-runner` default replica-set member count.
- Whether the suggested indexes are used by the recursive `$graphLookup` lookups.
- The WriteConflict-then-DuplicateKey sequence under concurrency.
- Nothing was run against a live mongod.

**Sources:**
- https://www.mongodb.com/try/download/community
- https://downloads.mongodb.org/current.json
- https://raw.githubusercontent.com/mongodb/homebrew-brew/master/Formula/mongodb-community.rb (and `@8.0.rb`)
- https://www.mongodb.com/docs/community-platform-support.md
- https://www.mongodb.com/docs/manual/reference/program/mongod.md
- https://www.mongodb.com/docs/manual/reference/command/replSetInitiate.md
- https://www.mongodb.com/docs/manual/core/transactions.md and https://www.mongodb.com/docs/manual/core/transactions-operations.md
- https://www.mongodb.com/docs/manual/reference/operator/aggregation/graphLookup/
- https://www.mongodb.com/docs/manual/reference/operator/aggregation/documents.md
- https://www.mongodb.com/docs/manual/changestreams.md
- https://www.mongodb.com/docs/manual/core/index-partial.md
- https://www.mongodb.com/docs/manual/reference/operator/query/exists.md
- https://raw.githubusercontent.com/mongodb/mongo/master/src/mongo/base/error_codes.yml
- https://github.com/mongodb/specifications/blob/master/source/transactions-convenient-api/transactions-convenient-api.md
- https://pymongo.readthedocs.io/en/stable/changelog.html
- https://raw.githubusercontent.com/mongodb/motor/master/README.md
- https://registry.npmjs.org/mongodb-runner
- PyPI JSON for pymongo, mongomock and pymongo-inmemory
- Installed package source under `/private/tmp/claude-501/s/568551962225/scratchpad/research-pymongo/lib/python3.11/site-packages/{pymongo,mongomock,pymongo_inmemory,anyio}`