# Archil persistent sandboxes and branchable disks: technical brief for Rewind (researched 2026-12-05)

**Verdict:** this can be built today. The Python SDK has everything needed for create, upload, fork, exec, collect and delete. I checked every method below against the installed package source, `archil` 0.26.0. Two limits shape the design:
- Running a command inside a persistent sandbox goes over WebSocket plus protobuf. There is no plain REST call for it, so use the SDK.
- The Free plan includes only about 1 vCPU-hour of sandbox compute per month.

I could not test against the live API because no key is available and I did not sign up. The snippets compile, and a dry run without a key fails cleanly at client init.

**Where things are:**
- Docs (raw markdown): `/private/tmp/claude-501/s/568551962225/scratchpad/research-archil/docs/`
- SDK source: `/private/tmp/claude-501/s/568551962225/scratchpad/research-archil/venv/lib/python3.11/site-packages/archil/` (cited below as `SDK/...`)
- Snippets: `/private/tmp/claude-501/s/568551962225/scratchpad/research-archil/snippets/rewind_archil.py` (SDK version) and `.../snippets/rewind_archil_rest.py` (REST fallback)

## 1. SDKs, install and auth
| | Python | TypeScript |
|-|-|-|
| Package | `archil` on PyPI, 0.26.0 (released 2026-12-03), Python 3.10 or later | `disk` on npm, 1.19.0. The `archil` npm package (0.2.3) re-exports `disk` and adds a CLI |
| Install | `pip install "archil==0.26.0"` | `npm install disk` |
| Dependencies | `httpx[http2]>=0.27`, `archil-api-types[process]==0.0.111` (protobuf), `synchronicity`, `websockets>=13` | — |

- **Source code:** github.com/archil-data/archil-sdk (both SDKs).
- **Docs:** https://docs.archil.com/sdks/overview.md and https://docs.archil.com/sdks/python.md
- **Auth environment variables:**
  - `ARCHIL_API_KEY` (required)
  - `ARCHIL_REGION` (required), one of `aws-us-east-1`, `aws-us-west-2`, `aws-eu-west-1`
  - `ARCHIL_MAX_THROTTLE_WAIT` (optional, default 10 seconds)
- **Regions:** `gcp-us-central1` exists but has no sandboxes or serverless exec (https://docs.archil.com/reference/regions.md).
- **Auth header:** `Authorization: Bearer key-...` (`SDK/_http.py::_auth_header`; https://docs.archil.com/api-reference/introduction.md).
  - API keys are tied to one region.
  - Create keys at https://console.archil.com/api-keys
- **REST base URLs** (`SDK/_regions.py`):
  - us-east-1: `https://control.green.us-east-1.aws.prod.archil.com`
  - us-west-2: `https://control.green.us-west-2.aws.prod.archil.com`
  - eu-west-1: `https://control.green.eu-west-1.aws.prod.archil.com`
  - The S3 endpoint is the same host with `control.` replaced by `s3.`
- **Response envelope:** `{"success": true, "data": {...}}`. Errors look like `{"success": false, "error": "...", "code": "..."}`.
- **Sync and async:** every SDK method is synchronous, and each has an `.aio` coroutine version (`SDK/__init__.py` docstring; `.aio` verified with `inspect`).
  - The module-level helpers (`archil.create_sandbox` and so on) are sync only.
  - In FastAPI, use `Archil()` with `client.sandboxes.create.aio(...)`, `sb.exec.aio(...)` and so on.
- **Errors:** everything subclasses `ArchilError(message, status, code)` (`SDK/errors.py`). Subclasses are `ArchilApiError`, `SandboxStartError`, `SandboxPauseError` and `SandboxFileTransferError`. The SDK retries 429, 5xx and network errors itself.

## 2. Operations (Python SDK, confirmed in `SDK/_sandbox.py`, `SDK/_sandboxes.py`, `SDK/_sandbox_files.py`, `SDK/_operations.py`)
**Create**
- `client.sandboxes.create(*, name, vcpu_count, mem_size_mib, base_image, image_id, env, max_ttl_seconds, idle_ttl_seconds, on_timeout, max_concurrent_execs, network, ports, mounts, labels, desktop=False, wait=True)`
- REST: `POST /api/sandboxes?wait=true` with body `{name, base_image, vcpu_count, mem_size_mib, env, labels, max_ttl_seconds, idle_ttl_seconds, on_timeout, ...}`. Returns 202 with a Sandbox.
- With `wait=True` the SDK polls `GET /api/sandboxes/{sid}` every 0.5 s until the status is `running`. It raises `SandboxStartError` if the status leaves `pending` for anything else.

**Fork**
- `sb.fork(*, name=None, labels=None, wait=True)` returns a new running Sandbox with its own copy-on-write root disk.
- REST: `POST /api/sandboxes/{sid}/fork?wait=true` with body `{name?, checkpoint?, labels?}`.
- The SDK first calls `POST /pause` (idempotent: a paused or stopped sandbox returns 200) and passes `checkpoint` from that response.
- **A running source is paused and then resumed on every fork call. Stop or pause the base first, then fork it concurrently.** The official parallel-agents guide does exactly this: `base.stop()`, then `ThreadPoolExecutor.map(base.fork)` (https://docs.archil.com/guides/agents/parallel-agents.md).
- A sandbox with extra disk mounts must be stopped before forking, otherwise the API returns 409 `sandbox_fork_mounted`.
- Forks of a stopped source cold-boot from disk.
- REST `checkpoint` accepts only the current session's checkpoint or the one before it.
- Docs: https://docs.archil.com/api-reference/sandboxes/fork-sandbox.md

**Write files**
- `sb.files.upload_file(local_path, remote_path, *, mode=None)`
- **In Python this takes a local path only.** Stage content through a temp file. The TypeScript `uploadFile` accepts bytes.
- It creates parent directories and replaces the file atomically. Internally it is `sb.run(shell script)` plus `send_input`.
- Alternative: `p = sb.run("cat > /work/f.json"); p.send_input(data); p.close_stdin(); p.wait()`. This is the same mechanism `upload_file` uses.

**Run a command**
- `sb.exec(command, *, cwd=None, env=None, timeout_seconds=None, terminal=False)` returns `SandboxProcessResult(status: "completed"|"failed"|"cancelled"|"timed_out", stdout: str, stderr: str, exit_code: Optional[int], exit_reason: Optional[str])` (`SDK/_models.py`).
- The command string is run by a shell, so `&&`, `$VAR` and similar work.
- `sb.run(...)` returns a handle with `.output()` (chunks with `.stream`, `.data`), `.wait()`, `.kill()`, `.send_input()`, `.close_stdin()`, `.disconnect()`, `.id` and `.cursor`.
- `sb.attach(process_id, offset=...)` reconnects to a running process.
- Transport: `POST /api/sandboxes/{sid}/connections` returns `{endpoint, token}`. The SDK then opens a WebSocket with subprotocol `archil.connect.v2` and protobuf messages (`SDK/_process_connection.py`, `SDK/_process_core.py`). This cannot practically be done with raw httpx.

**Read files back**
- `sb.files.download_file(remote_path, local_path)`, or simply `sb.exec("cat /work/out.json").stdout`.

**Lifecycle and delete**
- `sb.stop()` → `POST /stop`. Returns 200 if already inactive, 202 while stopping.
- `sb.pause()`, `sb.resume()`, `sb.start(mounts=...)`
- `sb.delete()` → `DELETE /api/sandboxes/{sid}`, returns 204.
  - The sandbox must be stopped, exited or failed.
  - It must have no child forks: delete forks first (otherwise 409, listing the child disk IDs).
  - A paused sandbox must be stopped before delete.
- Finding sandboxes:
  - `client.sandboxes.list(name=, name_prefix=, labels=, disk=)`
  - `client.sandboxes.get(id)`
  - `sb.refresh()`

**Timeouts**
- No limit per command inside a sandbox. `timeout_seconds` per process is optional.
- `max_ttl_seconds`: 60–86400, default 86400. On the Free plan a session is capped at 30 minutes.
- `idle_ttl_seconds`: 0–86400, default 1800. Set 0 to turn idle expiry off.
- `on_timeout`: `"pause"` (default) or `"delete"`. Forks inherit it.
- `sb.set_timeout(t, idle_ttl_seconds=)`
- SDK HTTP request timeout: `Archil(timeout=30)` per request. Create and fork waits are polling, so this timeout does not bound them.
- Capacity retry: `max_throttle_wait=10` seconds by default.
- Docs: https://docs.archil.com/compute/sandboxes/introduction.md

**Disk branches (alternative, not recommended here)**
- `disk.create_branch(name, from_checkpoint, from_branch=None)` → `POST /api/disks/{id}/branches`
- `disk.list_branches()`, `disk.get_branch(name)`
- **Creating a disk checkpoint needs a FUSE-mounted disk and the CLI** (`sudo archil mount ...; archil checkpoints create /mnt/archil name`). Python SDK 0.26.0 has no checkpoint-create method (`SDK/_operations.py`).
- Individual branches and checkpoints cannot be deleted.
- Docs: https://docs.archil.com/concepts/branches-and-checkpoints.md
- For Rewind, `sandbox.fork()` is the branch primitive.

## 3. Identifiers
- **Sandbox:** `sandbox_id` is a UUID string, for example `019d158e-7100-7000-8000-0123456789ab` (create and fork examples in the OpenAPI spec). In the SDK it is `sb.id`.
  - `name` must match `^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`, be at most 63 characters, and be unique per account (409 `sandbox_name_conflict`). A random name is generated if omitted.
- **Fork:** a fork is a full Sandbox with its own `sandbox_id`. No separate branch ID is exposed for sandbox forks; the internal root disk is not usable through the API.
- **Checkpoint:** `sb.checkpoint` is an optional string. It is present when the sandbox is pausing, paused, stopping or stopped. Its format is UNCONFIRMED.
- **Disk:** `dsk-` plus 16 hex characters.
- **Disk branch:** `Branch(root_filesystem_id, branch_name, filesystem_id, from_checkpoint_name, from_checkpoint_filesystem_id, created_at)` (`SDK/_models.py`).
- **Image:** `image_id` is 64 hex characters.
- **Process:** `proc.id` is a string. Its format is UNCONFIRMED.
- **Statuses:** pending, running, pausing, paused, stopping, stopped, exited, failed, deleting, deleted.

## 4. Runtime inside the sandbox
- **Machine:** a Firecracker microVM with its own kernel and KVM isolation. x86-64 only. Runs as root (uid 0). 1–32 vCPU and 0.25–64 GiB of memory.
- **Image:** any public linux/amd64 OCI image via `base_image`.
  - The default `node:24-bookworm` is "Debian 12 with Node.js 24, Python 3, git, curl and a C toolchain" (https://docs.archil.com/compute/sandboxes/images.md).
  - `python:3.13` is used in the official examples. It is a Debian-based Docker official image; Archil's docs do not state the exact Debian release, so my snippet prints `/etc/os-release` to check.
- **Running `python3 sim.py snapshot.json plan.json`: YES.** Upload the files, then `exec(..., cwd="/work")`. The official parallel-agents guide does the same thing: `upload_file` to `/app/...`, then `exec("python bench.py", cwd="/app")`.
- **Faster starts:** `client.images.build(source="python:3.13", vcpu_count=1, mem_size_mib=2048)`, then create with `image_id=`. This prepares a snapshot for that size. Whether this works on the Free plan is UNCONFIRMED.
- **Network on Free:** a managed allowlist only — PyPI, npm and other registries, GitHub/GitLab/Bitbucket, Docker Hub/GHCR/Quay, Debian/Ubuntu/Alpine mirrors, and model APIs including Anthropic and OpenAI. Custom policies are refused with 403 `sandbox_network_plan_required` (https://docs.archil.com/compute/sandboxes/firewall.md).
  - The OpenAPI `SandboxNetwork` description instead says Free gets "deny-all with no allowlist exceptions". These two sources conflict, so assume no network beyond PyPI-style hosts.
- **Network on paid plans:** unrestricted unless you set `network=SandboxNetwork(egress=SandboxEgressPolicy(default="deny", ...))`.

## 5. Limits, latency and pricing
**Concurrency**
- Concurrent sandboxes per plan: Free 5, Developer 20, Team 250. Whether stopped sandboxes count toward this is UNCONFIRMED.
- Concurrent attached commands per sandbox: 32 by default, up to 256 (`max_concurrent_execs`).
- A capacity or concurrency limit returns HTTP 429.
- Serverless exec: "hundreds in parallel".

**Latency**
- Checkpoint: 13 ms p50 / 19 ms p95. Branch: 33 ms p50 / 36 ms p95 (https://docs.archil.com/reference/limits.md). The launch blog post gives about 90 ms instead.
- **Sandbox create or boot time is not published (UNCONFIRMED).** A fork also adds pause time plus the fork's boot time.
- The parallel-agents guide says the whole 3-fork race, including the LLM calls, "usually takes well under a minute".
- Serverless exec, trivial command, default image: 82 ms median end to end, `queueMs` 37 ms. A non-default image boots on demand and is slower. The first use of a new image waits while it is converted.

**Pricing** (https://docs.archil.com/administration/billing.md)
- Sandboxes: $0.055 per vCPU-hour and $0.020 per GiB-hour, sampled each minute while running. Stopped or paused sandboxes are not charged for compute.
- Serverless exec: $0.05 per 1,000 calls.
- Developer plan: $10 monthly minimum.
- Free plan: no card required.
  - 1,000 serverless calls per month.
  - **1 hour of sandbox compute per month (1 vCPU-hour plus 2 GiB-hours).**
  - 30-minute sessions, 5 disks, hard caps.

**Budget on Free**
- One demo run (a 1 vCPU / 2 GiB base plus 3 forks, roughly a minute each) uses about 4 vCPU-minutes and 8 GiB-minutes.
- That allows roughly 15 runs a month before the cap. Clean up aggressively.

**Redeem code**
- Fetching https://console.archil.com/redeem?code=financehack (without signing in) shows a page saying "Create an account to redeem financehack". Sign-up options are email/password, GitHub, Google, or AgentID.
- The page does not state the amount, plan or expiry: UNCONFIRMED. A web search found nothing.
- After redeeming, `GET /api/billing/summary` returns the remaining `credits`.
- Per-sandbox cost: `GET /api/sandboxes/{sid}/usage` (REST only; not in the Python SDK).

## 6. Minimal working code (Python, async, FastAPI-friendly)
Full file: `/private/tmp/claude-501/s/568551962225/scratchpad/research-archil/snippets/rewind_archil.py`.
```python
import asyncio, json, os, tempfile, uuid
from pathlib import Path
from archil import Archil, ArchilError
WORKDIR = "/work"

async def upload_text(sb, text, remote_path, mode=0o644):
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=Path(remote_path).suffix) as f:
        f.write(text); tmp = f.name
    try: await sb.files.upload_file.aio(tmp, remote_path, mode=mode)
    finally: os.unlink(tmp)

async def run_branches(snapshot: dict, sim_source: str, plans: list[dict]) -> list[dict]:
    run_id = uuid.uuid4().hex[:8]; labels = {"app": "rewind", "run": run_id}
    async with Archil(timeout=60) as client:                     # ARCHIL_API_KEY / ARCHIL_REGION
        base = await client.sandboxes.create.aio(name=f"rewind-base-{run_id}", base_image="python:3.13",
            vcpu_count=1, mem_size_mib=2048, max_ttl_seconds=900, idle_ttl_seconds=300, labels=labels)
        forks = []
        try:
            await upload_text(base, json.dumps(snapshot), f"{WORKDIR}/snapshot.json")
            await upload_text(base, sim_source, f"{WORKDIR}/sim.py", mode=0o755)
            base = await base.stop.aio()                          # freeze baseline -> safe concurrent forks
            forks = list(await asyncio.gather(*[base.fork.aio(name=f"rewind-{run_id}-b{i}",
                        labels={**labels, "branch": str(i)}) for i in range(len(plans))]))
            async def run_one(i, sb, plan):
                await upload_text(sb, json.dumps(plan), f"{WORKDIR}/plan.json")
                res = await sb.exec.aio("python3 sim.py snapshot.json plan.json", cwd=WORKDIR, timeout_seconds=120)
                out = {"branch": i, "sandbox_id": sb.id, "status": res.status, "exit_code": res.exit_code, "stderr": res.stderr[-2000:]}
                try: out["result"] = json.loads(res.stdout)
                except json.JSONDecodeError: out["raw_stdout"] = res.stdout[-2000:]
                return out
            return list(await asyncio.gather(*[run_one(i, sb, p) for i, (sb, p) in enumerate(zip(forks, plans))]))
        finally:
            for sb in [*forks, base]:                             # children first; delete needs stopped
                try: sb = await sb.stop.aio(); await sb.delete.aio()
                except ArchilError as e: print("cleanup failed", sb.id, e.status, e.code, e)
```
Also add a startup sweeper for leaked sandboxes: `for s in await client.sandboxes.list.aio(labels={"app": "rewind"}): ...` stop then delete, forks before their parent. Consider `on_timeout="delete"` as a safety net. A sandbox that still has forks is stopped instead of deleted.

## REST-only fallback (raw httpx, no sandbox fork)
Full file: `/private/tmp/claude-501/s/568551962225/scratchpad/research-archil/snippets/rewind_archil_rest.py`. It fans out serverless execs on one disk. Each call is a fresh microVM, costs one of the 1,000 free calls, is capped at 5 minutes (then 504), returns at most 4 MiB of stdout, and accepts a command of at most 100 KiB.
```python
r = await c.post(f"{CONTROL}/api/disks", json={"name": "rewind-xxxx"}); disk_id = r.json()["data"]["diskId"]
await c.put(f"{S3}/{disk_id}/snapshot.json", content=b"...")          # same Bearer key (SDK/_http.py::_s3_client)
r = await c.post(f"{CONTROL}/api/disks/{disk_id}/exec",
                 json={"command": "python3 sim.py snapshot.json plans/plan_0.json", "baseImage": "python:3.13"})
d = r.json()["data"]   # {"exitCode", "stdout", "stderr", "timing": {"totalMs","queueMs","executeMs"}}
await c.delete(f"{CONTROL}/api/disks/{disk_id}")
```
- In the SDK this is `archil.create_disk(name=)`, `disk.put_object(key, body)`, `disk.exec(cmd, base_image=)` → `ExecResult(exit_code, stdout, stderr, timing)`, and `disk.delete()`.
- Running `archil.exec()` with no disks is allowed per the SDK docstring but forbidden by the REST spec (`disks` required): UNCONFIRMED.
- Persistent-sandbox lifecycle also works over raw REST (create, stop, fork, delete as listed above), but running commands inside a sandbox does not.

## TypeScript equivalents (docs-confirmed; not needed since Python works)
`archil.createSandbox({name, baseImage, vcpuCount, memSizeMiB})`, `sb.files.uploadFile(bytes, path, {mode})`, `sb.exec(cmd, {cwd, env, timeoutSeconds})` → `{stdout, stderr, exitCode, status}`, `sb.fork({name, labels})`, `sb.stop()`, `sb.delete()`.

## Other gotchas
- `sandbox.processes.start(...)` from the launch blog is deprecated ("removed in the next version"). Use `run` or `exec`, and pin `archil==0.26.0`.
- Write anything you need to keep to a file and read it back, or print it to stdout. Writes in a fork are invisible to the base and to sibling forks.
- A "branch" is not a security boundary for disks, but each sandbox fork is its own VM.

## Unknown or UNCONFIRMED
- Sandbox create, boot and fork-to-running latency.
- What the `financehack` code grants.
- The Free-plan egress conflict (managed allowlist vs deny-all).
- Whether stopped sandboxes count toward the concurrency cap.
- The format of checkpoint and process IDs.
- Disk-less serverless `exec`.
- Whether public-image prebuilds work on Free.

## Live verification (2026-12-05)
Everything in this section was run against the live API (`aws-us-east-1`) with `archil==0.26.0` from the project venv. Unless marked "not verified", each item was observed directly. Keys were loaded from `.env.live` and never printed. Every script and report is in `/private/tmp/claude-501/s/568551962225/scratchpad/live/archil/`:
- Scripts: `smoke.py` (raw-SDK flow), `smoke2.py` (egress deny plus the real `ArchilSandboxProvider`), `smoke3.py` (deny probe plus TTL).
- Redacted reports: `report_*.json`.

### Account and plan (`GET /api/billing/summary`, raw REST to the official control host)
- **Plan:** `{"id": "free", "name": "Free"}`. The hackathon credit is already on the account:
  - $200 prepaid credit
  - 99,999 vCPU-hours, 399,998 GiB-hours and 9,999,000 serverless calls, all expiring `2026-12-06T17:53:02Z`
  - The normal monthly Free grant on top: 1 vCPU-hour, 2 GiB-hours and 1,000 calls, resetting `2027-01-05`.
- **Budget:** compute budget is not a constraint until the hackathon credit expires. After it expires, the §5 Free-plan math applies.
- **Concurrency:** 4 sandboxes at once (1 stopped baseline plus 3 running forks) worked with no 429. The Free cap of 5 was **not** tested.

### Verified SDK calls and returned objects
| Step | Exact call | Observed |
|-|-|-|
| client | `Archil(api_key=..., region="aws-us-east-1", timeout=30)` | `archil._wrapped.Archil`; no network call at init (0.1 ms) |
| list | `client.sandboxes.list()` / `.list(labels={"app": "rewind"})` / `.list(name_prefix="rwlc-")` | `list[Sandbox]`; 16–124 ms. Deleted sandboxes never appear |
| create | `client.sandboxes.create(name=, base_image="python:3.13", vcpu_count=1, mem_size_mib=1024, max_ttl_seconds=900, idle_ttl_seconds=300, on_timeout="delete", labels={...}, wait=True)` | `archil._wrapped.Sandbox`, `status="running"` on return; **388–741 ms** (5 creates) |
| exec | `sb.exec(cmd, cwd=None\|"/work", timeout_seconds=N)` | `SandboxProcessResult(status, stdout: str, stderr: str, exit_code, exit_reason)`. The first exec on a fresh VM took 820 ms (connection setup); later execs took 15–157 ms |
| upload | `sb.files.upload_file(local_path, "/work/x", mode=0o444\|0o755\|0o644)` | Creates `/work` (absent in the image); modes applied (`-r--r--r--`, `-rwxr-xr-x`); sha256 matches local; 33–262 ms |
| download | `sb.files.download_file("/work/result.json", local_path)` | Byte-identical to `cat`; 36–56 ms |
| stop | `stopped = sb.stop()` | Returns a **new** `Sandbox` with `status="stopped"`, `exit_reason="stopped by user"`, `checkpoint` set. The **old handle still says `running`**. Running→stopped took 0.55–2.63 s; stop on an already-stopped sandbox took 15 ms (idempotent) |
| fork | `stopped.fork(name=, labels={...})`, 3 threads at once on the same stopped handle | Each fork returns `status="running"` in 0.75–2.75 s; wall time for 3 was 1.04 s. The baseline stays `stopped`. `labels=` replaces the parent's labels. Forks inherit `on_timeout`, TTLs, image and the network policy |
| delete | `stopped.delete()` | Returns `None` in 24–32 ms. Afterwards `client.sandboxes.get(id)` and `.stop()` raise `ArchilApiError(status=404, code="not_found", "Sandbox not found")` **immediately**. No `deleting` or `deleted` status was ever observed |

**Identifiers**
- **Sandbox ID:** a UUIDv7-style string, for example `01a24770-bc89-7356-8f75-a54ac16e7bbf`. Forks get their own ID of the same form.
- **Checkpoint:** a 52-character string starting with `sandbox-` followed by the sandbox ID.
- **Root disks:** shown only in error text, as `dsk-000000000026cabd` style IDs.
- **Image digest:** the `image_digest` attribute was a `sha256:...` value. Platform is `amd64`, `max_concurrent_execs` is 32.

**`SandboxProcessResult` semantics**

| Case | `status` | `exit_code` | `exit_reason` / output |
|-|-|-|-|
| Non-zero exit, e.g. `python3 rewind_sim.py` with no args | `"completed"` (not `"failed"`) | `2` | Usage message on stderr |
| `timeout_seconds=2` on `sleep 8` | `"timed_out"` | `None` | `"process timed out"` (after 2.0 s) |
| `cwd` that does not exist | `"failed"` | `None` | `"Exec failed: No such file or directory (os error 2)"` |

**Error codes seen**

| Action | Result |
|-|-|
| Delete a parent that still has forks | `ArchilApiError(409, "sandbox_has_forks")`: "sandbox has dependent forks: delete 3 child sandbox disks first: dsk-..." |
| Delete a running sandbox | `ArchilApiError(409, "sandbox_not_deletable")`: "Stop the sandbox before deleting it unless it has exited or failed" |

**Runtime in `python:3.13`**
- Debian GNU/Linux 13 (trixie), Python 3.13.18, x86_64, uid 0.
- `nproc` reports 1. MemTotal is about 974 MiB for `mem_size_mib=1024`.
- Root filesystem: `/dev/mapper/archil-root`, 1007G. `curl` is present.

**Simulator**
- Command: `python3 rewind_sim.py snapshot.json plan.json result.json` with `cwd="/work"`.
- Runs in 57–144 ms per fork.
- The stdout JSON (3,910–4,627 bytes, even for an empty snapshot) and `result.json` both match a local `rewind_sim.simulate()` exactly, apart from `duration_ms`.
- Plan verdicts: PASS for PLAN-A, PASS for PLAN-B, FAIL for PLAN-C.
- Fork isolation: a file written in fork 0 is invisible in fork 1.

### The real adapter, run live (`ArchilSandboxProvider`, imported unmodified, leak sweeper disabled for the run)
- **`health_check()`:** `LIVE`, `sandboxes.list` took 30 ms.
- **`run_branches(snapshot, rewind_sim.py, 3 plans)`:** 3/3 branches succeeded, each result identical to local `simulate()`.
  - Total 4.84 s: create 388 ms, uploads 349 ms, runtime check 43 ms, stop 1,056 ms, forks 747–2,748 ms (all started at +1,837 ms), exec 108–144 ms.
  - Cleanup took 2.75 s with `cleanup_errors=[]`. Nothing was left under the run's label.
- **Base-class primitive path, `SandboxProvider.run_branches(p, ...)` with 2 plans:** 2/2 succeeded and matched local.
  - Run took 4.33 s. Total wall time was 9.73 s, because the base class deletes forks one at a time.

### Secrets and isolation
- **Sandbox environment:** a baseline and three forks were checked. The variable names are `ARCHIL_CONTAINER_ID`, `ARCHIL_DISK_ID`, `ARCHIL_REGION`, `ARCHIL_SANDBOX_ENDPOINT_SUFFIX` (injected by the platform; not credentials), `GPG_KEY` (from the python image), `HOME`, `LANG`, `PATH`, `PWD`, `PYTHON_SHA256` and `PYTHON_VERSION`.
- **No secret values:** none of our values appear anywhere in the sandbox environment. That covers the Archil key, the MongoDB URI and its user, password and host, Cognee and Nimble. The SDK does not forward `ARCHIL_API_KEY`, and the adapter never passes `env=`.
- **Egress is open by default (contradicts §4):** from the baseline, `pypi.org`, `github.com`, `example.com` and `www.google.com` all returned HTTP 200 in 16–69 ms. Raw TCP to `1.1.1.1:443` and `8.8.8.8:53` connected, and DNS resolved. So today a sandbox *could* reach MongoDB Atlas or any other host. That is harmless only because no credentials go in.
- **Deny-all is available on this account:**
  - `create(..., network=SandboxNetwork(egress=SandboxEgressPolicy(default="deny")))` was accepted with no 403, and `sb.get_network()` echoes it.
  - **Forks inherit it.**
  - Uploads and exec still work, because they go over the control-plane channel.
  - DNS lookup, TCP to 1.1.1.1:443 and HTTPS to pypi each hung until their 4 s timeouts, and curl reported HTTP code `000`.
  - The first deny probe, which had no DNS timeout, hit the 90 s exec timeout.
- **TTL safety net:** a *running* sandbox with `max_ttl_seconds=60, on_timeout="delete"` was deleted (404) at about 60.6 s. A *stopped* sandbox with the same settings was still `stopped` 150 s later. **TTLs do not reap stopped sandboxes.**

### Adapter mismatches and gaps (`backend/app/integrations/archil_adapter.py`)
1. **No egress policy (lines 365–368, and the docstring at 20–22).** `sandboxes.create` is called without `network=`, so the baseline and every fork have open internet egress (verified).
   - Fix: `from archil import SandboxNetwork, SandboxEgressPolicy` and pass `network=SandboxNetwork(egress=SandboxEgressPolicy(default="deny"))`. This is verified to work on this plan, to be inherited by forks, and not to affect upload or exec.
   - The offline fake's `create(**kw)` (tests line 232) already accepts the extra kwarg.
2. **The TTL "safety net" does not cover the stopped baseline (comment at line 151; stop at line 572; sweeper at lines 683–739).** `on_timeout="delete"` only reaps *running* sandboxes. If the process dies after the baseline is stopped, it leaks until `sweep_leaked` runs. That sweep only runs from a later `run_branches` call, at most every 300 s, and only for sandboxes older than 1,800 s.
   - A fork that `_bounded` gave up on (line 239) but that later booted stays running for up to `max_ttl_seconds=900`. Until then it blocks deleting its baseline (`409 sandbox_has_forks`).
   - Suggestions: also sweep on startup or health, and lower `sweep_max_age_s`. A full run takes about 5–8 s, so 10 minutes would be safe.
3. **Timeouts are about 100× the measured latencies (lines 153–157).** Create is bounded at 240 s against 0.4–0.7 s measured; fork at 180 s against 0.75–2.75 s; steps at 120 s against at most 2.6 s; cleanup at 120 s against at most 2.7 s. This is not incorrect, but a hung call stalls the demo for minutes, and an abandoned call can still create a sandbox that cleanup never sees. 30–60 s would be enough.
4. **Exit 1 drops the simulator's JSON (lines 646–657).** Only exit 0 is parsed. On exit 1 (`ok: false`, snapshot validation failed), `rewind_sim.py` still prints the full JSON with `fatal` reasons on stdout, and stderr is empty. The branch error therefore reads `simulator exit 1 (completed): ` with no reason. Parse stdout on exit 1 so the `fatal` reasons show up.
5. **`execute_simulation` truncates stdout (line 488).** It returns `stdout[-4000:]`, but even empty-snapshot results are 3.9–4.6 KB, so that field is already unparseable for 2 of 3 plans. `collect_result` uses the untruncated `_last_stdout`, so results are correct. Real snapshots will be larger. If stdout size ever becomes a problem, `files.download_file` is the robust fallback (verified).
6. **`_GONE_STATUSES` is dead code (lines 77 and 703).** `deleting` and `deleted` are never observed. Deleted sandboxes vanish from `list()` and `get()` returns 404 immediately. The live test's leftover assertion (tests line 806) passes vacuously. This is harmless.
7. **The base-class primitive path cleans up one sandbox at a time (`base.py` lines 127–136).** It took about 5.4 s for 2 forks plus the baseline. The adapter's own `run_branches` cleans up concurrently, taking 2.7 s for 3 forks plus the baseline. This matters only if something uses the base-class path.
8. **No cap on the number of plans (line 582). Not verified.** The Free plan allows 5 concurrent sandboxes per the docs. One stopped baseline plus 3 forks worked; more than 4 forks, and whether stopped sandboxes count toward the cap, were not tested. The SDK retries a capacity 429 for `max_throttle_wait=10` s, then raises. Cap plans at 4, or pass `max_throttle_wait` to `Archil(...)`.

**Verified correct, no change needed:**
- explicit `api_key=`, `region=` and `base_url=None`, with no environment changes
- region list, which matches `_regions.py` minus gcp
- every create kwarg, including `on_timeout="delete"` and 1,024 MiB
- uploading before the `cwd="/work"` runtime check (`/work` does not exist until the first upload)
- status and exit-code handling
- using the object *returned* by `stop()`
- concurrent forks from one stopped handle across threads
- the fork label set
- cleanup order of forks before the baseline, with stop before delete
- treating 404 as already gone in `_destroy`
- `_orphan_from` is the one item that was not exercised live: no start failure occurred.

### Resources created and deleted (all confirmed with `get` → 404 and an empty account `list()`)
- **Raw SDK, run 1** (stopped by a bug in my script after create): `01a24770-9139-7624-a304-882e240fda14` `rwlc-base-fea05256`.
- **Raw SDK, run 2:**
  - baseline `01a24770-bc89-7356-8f75-a54ac16e7bbf` `rwlc-base-5a3b513e`
  - forks `01a24770-d8e0-7c4a-844f-acfd1b6789a4` (`-b0`), `01a24770-d8df-7618-8f98-5036d8605b05` (`-b1`) and `01a24770-d8e2-702f-8415-5807065f9844` (`-b2`)
- **Deny test:** `01a24772-a4c0-704d-9c77-6d8d89ea6118` `rwlc-deny-d5a23f48`, and its fork `01a24774-1391-7209-8013-1d094bfedab9` `rwlc-deny-d5a23f48-f0`.
- **Adapter `run_branches`:**
  - baseline `01a24775-837e-7c24-bd32-1d01522f6651` `rewind-base-236454013c`
  - forks `01a24775-8ac0-79c8-bbf2-b1156ec6a329`, `01a24775-8abe-7ed6-92e3-b21d8122a432` and `01a24775-8ac2-7476-a5f2-1c6b96a3d4f3` (`rewind-236454013c-b0`, `-b1`, `-b2`)
- **Adapter primitive path:** baseline `01a24775-a137-7367-87f2-c12850cc1ebb`; forks `01a24775-adff-77cb-a2a7-3a7074f48faa` and `01a24775-adfd-7cda-a500-a8bc132aaad6`. All were deleted by the adapter itself.
- **Deny probe 2:** `01a24776-c8de-7782-b19e-8974835c9ed1` `rwlc-deny2-61f36fe4`.
- **TTL test:**
  - `01a24777-0648-7778-9c96-fd6c2d93bcbf` `rwlc-ttl-run-61f36fe4` was deleted **by Archil's TTL**
  - `01a24777-1522-729d-bac2-b344131afae4` `rwlc-ttl-stop-61f36fe4` was still stopped after its TTL, so my script deleted it.
- **Total:** 17 sandboxes, 0 remaining.
