# Rewind — frontend

Financial-operations command center for **Rewind**, the autonomous financial recovery agent.
Single-page React app that watches the backend recover a misallocated payment end-to-end:
detection → blast radius → sandboxed recovery plans → policy → atomic commit → memory lesson → learning test.

All data comes from the backend API (`docs/API_CONTRACT.md`). There is no mock data in the UI.

## Requirements

- Node.js ≥ 20.19 (developed with Node 24)
- The Rewind backend running on `http://localhost:8000` (Vite proxies `/api` there)

## Commands

```bash
cd frontend
npm install          # install pinned dependencies
npm run dev          # dev server on http://localhost:5173 (proxies /api → http://localhost:8000, incl. SSE)
npm run typecheck    # tsc --noEmit (strict)
npm run build        # typecheck + production build into dist/
npm run preview      # serve dist/ on http://localhost:4173 (same /api proxy)
```

Point the proxy at a different backend with `REWIND_BACKEND_URL=http://host:port npm run dev`.

## Demo flow

1. **Create financial incident** — `POST /api/demo/create-incident` (accounting agent misallocates PAY-9001).
2. **Submit corrected remittance** — `POST /api/demo/submit-evidence`; recovery runs server-side, the UI polls.
3. **Run new incident with learned memory** — `POST /api/demo/run-learning-test`.

Use the tenant switch (acme = AUTONOMY, borealis = CONSERVATIVE) to show the approval path, and
**Reset demo** (`POST /api/demo/reset`) between runs.

## Structure

```
src/
  App.tsx                     page layout, polling cadence, actions, toasts
  api/client.ts               typed fetch wrapper (surfaces backend `detail`, detects unreachable backend)
  types/api.ts                types for every endpoint in docs/API_CONTRACT.md
  hooks/usePolling.ts         setTimeout-chained polling with JSON de-duplication
  hooks/useEventFeed.ts       incremental /api/events?after_seq polling
  hooks/useFlash.ts           value / row change highlighting
  lib/format.ts, lib/status.ts  money (integer cents → Intl USD), dates, status → colour
  components/
    Header.tsx                wordmark, tenant selector, provider status pills, reset
    DemoControls.tsx          the three demo steps + latest incident status
    MetricsRow.tsx            ledger summary + metrics
    state/                    financial state (invoices, payments, allocations, collections, forecast)
    graph/                    React Flow dependency graph (deterministic layered layout, node drawer)
    ActivityFeed.tsx          agent event stream
    recovery/                 incident stepper, investigation, blast radius, sandbox plan cards,
                              approval, policy, execution, memory evolution, learning test
```

Polling: ledger / dependencies / incidents / incident detail / events / metrics every 1 s while the latest
incident is non-terminal (or right after an action), every 4 s otherwise; memory at 2× that interval;
`/api/health` every 10 s.

All companies, invoices and payments are synthetic. No real money moves and no messages are sent.
