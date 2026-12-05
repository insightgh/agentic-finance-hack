import { RefreshCw, ServerCrash, TriangleAlert } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, ApiError, errorMessage } from './api/client';
import { ActivityFeed } from './components/ActivityFeed';
import { DemoControls, type DemoAction } from './components/DemoControls';
import { DependencyGraph } from './components/graph/DependencyGraph';
import { Header } from './components/Header';
import { MetricsRow } from './components/MetricsRow';
import { LearningTest } from './components/recovery/LearningTest';
import { MemoryEvolution } from './components/recovery/MemoryEvolution';
import { RecoverySection } from './components/recovery/RecoverySection';
import { FinancialState } from './components/state/FinancialState';
import { ToastStack, useToasts } from './components/ui/Toasts';
import { useEventFeed } from './hooks/useEventFeed';
import { usePolling } from './hooks/usePolling';
import { money } from './lib/format';
import { isTerminalIncident } from './lib/status';
import type { DependencyNodeStatus, FeedbackType, LearningTestResult } from './types/api';

const FAST_MS = 1000;
const SLOW_MS = 4000;
const HEALTH_MS = 10000;
const TENANT_KEY = 'rewind.tenant';

function initialTenant(): string {
  try {
    return localStorage.getItem(TENANT_KEY) || 'acme';
  } catch {
    return 'acme';
  }
}

function newer(a: LearningTestResult | null, b: LearningTestResult | null): LearningTestResult | null {
  if (!a) return b;
  if (!b) return a;
  if (a.run_id === b.run_id) return b;
  return (a.created_at ?? '') >= (b.created_at ?? '') ? a : b;
}

export default function App() {
  const [tenantId, setTenantId] = useState<string>(initialTenant);
  const [epoch, setEpoch] = useState(0);
  const [pending, setPending] = useState<DemoAction | null>(null);
  const [approvalPending, setApprovalPending] = useState<'approve' | 'reject' | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [boostUntil, setBoostUntil] = useState(0);
  const [, setTick] = useState(0);
  const [learning, setLearning] = useState<LearningTestResult | null>(null);
  const [createdPaymentId, setCreatedPaymentId] = useState<string | null>(null);
  const [pollMs, setPollMs] = useState(SLOW_MS);
  const { toasts, notify, dismiss } = useToasts();

  const scope = `${tenantId}:${epoch}`;

  // ------------------------------------------------------------------ polling
  const health = usePolling((s) => api.health(s), HEALTH_MS, 'health');
  const tenants = usePolling((s) => api.tenants(s), 15000, `tenants:${epoch}`);
  const incidents = usePolling((s) => api.incidents(tenantId, s), pollMs, `incidents:${scope}`);
  const latest = incidents.data?.[0] ?? null;
  const latestId = latest?.incident_id ?? null;

  const ledger = usePolling((s) => api.ledger(tenantId, s), pollMs, `ledger:${scope}`);
  // The latest incident id is read at fetch time, so the graph is not cleared when an incident appears.
  const graph = usePolling((s) => api.dependencies(tenantId, latestId, s), pollMs, `deps:${scope}`);
  const detail = usePolling(
    latestId ? (s) => api.incident(tenantId, latestId, s) : null,
    pollMs,
    `detail:${scope}:${latestId ?? 'none'}`,
  );
  const metrics = usePolling((s) => api.metrics(tenantId, s), pollMs, `metrics:${scope}`);
  const memory = usePolling((s) => api.memory(tenantId, s), pollMs * 2, `memory:${scope}`);
  const feed = useEventFeed(tenantId, pollMs, scope);

  const refreshGraph = graph.refresh;
  useEffect(() => {
    refreshGraph();
  }, [latestId, refreshGraph]);

  // ------------------------------------------------------------------ cadence
  const boosted = boostUntil > Date.now();
  const fast = (!!latest && !isTerminalIncident(latest.status)) || boosted || pending !== null || approvalPending !== null;
  useEffect(() => {
    setPollMs(fast ? FAST_MS : SLOW_MS);
  }, [fast]);
  useEffect(() => {
    const ms = boostUntil - Date.now();
    if (ms <= 0) return;
    const t = setTimeout(() => setTick((x) => x + 1), ms + 25);
    return () => clearTimeout(t);
  }, [boostUntil]);
  const boost = (ms: number) => setBoostUntil(Date.now() + ms);

  // Keep the selected tenant valid.
  useEffect(() => {
    const list = tenants.data;
    if (list && list.length && !list.some((t) => t.tenant_id === tenantId)) {
      setTenantId(list[0].tenant_id);
    }
  }, [tenants.data, tenantId]);

  const refreshAll = useCallback(() => {
    incidents.refresh();
    ledger.refresh();
    graph.refresh();
    detail.refresh();
    metrics.refresh();
    memory.refresh();
    feed.refresh();
    tenants.refresh();
  }, [
    incidents.refresh,
    ledger.refresh,
    graph.refresh,
    detail.refresh,
    metrics.refresh,
    memory.refresh,
    feed.refresh,
    tenants.refresh,
  ]);

  // ------------------------------------------------------------------ derived
  const statusMap = useMemo(() => {
    const m = new Map<string, DependencyNodeStatus>();
    for (const n of graph.data?.nodes ?? []) m.set(n.id, n.status);
    return m;
  }, [graph.data]);

  const payments = ledger.data?.payments ?? [];
  const hasPayment = payments.some((p) => p.payment_id === (createdPaymentId ?? 'PAY-9001'));
  const learningResult = newer(memory.data?.latest_learning_test ?? null, learning);
  const step1Done = !!latest || hasPayment;
  const step2Done = !!latest;
  const step3Done = !!learningResult;
  const hasLesson =
    (memory.data?.records ?? []).some((r) => r.memory_type === 'LESSON') || (ledger.data?.summary.lessons_learned ?? 0) > 0;

  const healthErr = health.error;
  const unreachable = healthErr instanceof ApiError ? healthErr.unreachable : !!healthErr;
  const anyAction = pending !== null || approvalPending !== null;

  // ------------------------------------------------------------------ actions
  async function runAction<T>(action: DemoAction, label: string, fn: () => Promise<T>, onOk: (r: T) => void, boostMs = 30000) {
    setPending(action);
    boost(boostMs);
    try {
      const r = await fn();
      onOk(r);
    } catch (err) {
      notify('error', `${label} failed`, errorMessage(err));
    } finally {
      setPending(null);
      refreshAll();
    }
  }

  const onReset = () =>
    runAction(
      'reset',
      'Reset demo',
      () => api.resetDemo(tenantId),
      (r) => {
        setLearning(null);
        setCreatedPaymentId(null);
        setEpoch((e) => e + 1);
        notify('success', 'Demo reset', `Synthetic state restored for ${r?.tenants?.join(', ') || tenantId}.`);
      },
      5000,
    );

  const onCreate = () =>
    runAction(
      'create',
      'Create financial incident',
      () => api.createIncident(tenantId),
      (r) => {
        setCreatedPaymentId(r.payment_id ?? null);
        notify(
          'info',
          'Financial incident created',
          `${r.payment_id} applied by the accounting agent (${r.allocation_id}). State v${r.state_version}.`,
        );
      },
      15000,
    );

  const onSubmitEvidence = () =>
    runAction(
      'evidence',
      'Submit corrected remittance',
      () => api.submitEvidence(tenantId),
      (r) => {
        notify(
          'success',
          `Verified remittance ${r.evidence_id} submitted`,
          `Detection: ${r.detection}${r.incident_id ? ` · ${r.incident_id}` : ''}. Rewind is recovering autonomously…`,
        );
      },
      60000,
    );

  const onLearningTest = () =>
    runAction(
      'learning',
      'Learning test',
      () => api.runLearningTest(tenantId),
      (r) => {
        setLearning(r);
        const s = r.summary;
        notify(
          s.rewind_correct > s.baseline_correct ? 'success' : 'info',
          'Learning test complete',
          `Baseline ${s.baseline_correct}/${s.cases} correct · Rewind ${s.rewind_correct}/${s.cases} correct`,
        );
      },
      15000,
    );

  const onApprove = async (approvalId: string, role: string, feedbackType: FeedbackType, note: string) => {
    setApprovalPending('approve');
    boost(60000);
    try {
      const r = await api.approve(approvalId, {
        tenant_id: tenantId,
        approved_by: `${role}@${tenantId} (demo)`,
        feedback_type: feedbackType,
        note,
      });
      notify('success', 'Approval recorded', `${approvalId} ${r?.approval?.status ?? 'APPROVED'} — Rewind will execute the approved plan.`);
    } catch (err) {
      notify('error', 'Approval failed', errorMessage(err));
    } finally {
      setApprovalPending(null);
      refreshAll();
    }
  };

  const onReject = async (approvalId: string, role: string, reason: string) => {
    setApprovalPending('reject');
    boost(30000);
    try {
      await api.reject(approvalId, {
        tenant_id: tenantId,
        rejected_by: `${role}@${tenantId} (demo)`,
        reason: reason || 'Rejected from the Rewind console',
      });
      notify('info', 'Approval rejected', `${approvalId} rejected. No changes were committed.`);
    } catch (err) {
      notify('error', 'Reject failed', errorMessage(err));
    } finally {
      setApprovalPending(null);
      refreshAll();
    }
  };

  const onRetrySync = async () => {
    setSyncing(true);
    boost(20000);
    try {
      await api.syncMemory(tenantId);
      notify('info', 'Memory sync requested', 'Retrying the pending memory outbox.');
    } catch (err) {
      notify('error', 'Memory sync failed', errorMessage(err));
    } finally {
      setSyncing(false);
      refreshAll();
    }
  };

  const onTenantChange = (id: string) => {
    if (id === tenantId) return;
    setTenantId(id);
    setLearning(null);
    setCreatedPaymentId(null);
    try {
      localStorage.setItem(TENANT_KEY, id);
    } catch {
      /* ignore */
    }
  };

  // ------------------------------------------------------------------ render
  const tenant = tenants.data?.find((t) => t.tenant_id === tenantId);

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <Header
        health={health.data}
        healthLoaded={!health.loading}
        healthStale={!!health.error}
        tenants={tenants.data}
        tenantId={tenantId}
        onTenantChange={onTenantChange}
        busy={anyAction}
      />

      {healthErr ? (
        <div role="alert" className="border-b border-negative-100 bg-negative-50">
          <div className="mx-auto flex max-w-[1920px] items-center gap-3 px-6 py-2 text-[13px]">
            <ServerCrash className="h-4 w-4 shrink-0 text-negative-600" />
            <span className="font-semibold text-negative-700">{unreachable ? 'Backend unreachable at /api' : 'Backend health check failed'}</span>
            <span className="truncate text-negative-700">
              {unreachable ? 'Start the Rewind API on http://localhost:8000. Showing last known data; retrying every 10s.' : healthErr.message}
            </span>
            <button
              type="button"
              className="ml-auto inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md bg-panel px-2.5 text-xs font-medium text-negative-700 ring-1 ring-negative-100 transition-colors hover:bg-negative-50"
              onClick={() => {
                health.refresh();
                refreshAll();
              }}
            >
              <RefreshCw className="h-3 w-3" /> Retry now
            </button>
          </div>
        </div>
      ) : health.data && health.data.status !== 'ok' ? (
        <div role="status" className="border-b border-warning-100 bg-warning-50">
          <div className="mx-auto flex max-w-[1920px] items-center gap-2 px-6 py-1.5 text-xs text-warning-700">
            <TriangleAlert className="h-3.5 w-3.5" />
            Backend reports status <span className="font-mono font-semibold">{health.data.status}</span>
          </div>
        </div>
      ) : null}

      <main className="mx-auto flex max-w-[1920px] flex-col gap-5 px-6 py-5">
        <DemoControls
          pending={pending === 'reset' ? null : pending}
          onCreate={onCreate}
          onSubmitEvidence={onSubmitEvidence}
          onLearningTest={onLearningTest}
          onReset={onReset}
          resetting={pending === 'reset'}
          step1Done={step1Done}
          step2Done={step2Done}
          step3Done={step3Done}
          latestIncident={latest}
          fastPolling={pollMs === FAST_MS}
          disabled={pending === 'reset' || approvalPending !== null}
        />

        <MetricsRow summary={ledger.data?.summary} metrics={metrics.data} />

        <div className="grid h-[clamp(620px,calc(100vh-290px),880px)] grid-cols-[minmax(340px,0.95fr)_minmax(0,1.9fr)_minmax(290px,0.85fr)] gap-5">
          <FinancialState
            ledger={ledger.data}
            loading={ledger.loading}
            error={ledger.error}
            statusMap={statusMap}
            resetKey={`${scope}:${graph.data ? 'graph' : 'nograph'}`}
            className="h-full min-h-0"
          />
          <DependencyGraph
            graph={graph.data}
            loading={graph.loading}
            error={graph.error}
            incidentId={latestId}
            hasPayment={hasPayment}
            className="h-full min-h-0"
          />
          <ActivityFeed events={feed.events} loading={feed.loading} error={feed.error} live={!feed.error && pollMs === FAST_MS} className="h-full min-h-0" />
        </div>

        <RecoverySection
          tenantId={tenantId}
          tenants={tenants.data}
          incident={latest}
          detail={detail.data}
          detailLoading={detail.loading}
          detailError={detail.error}
          incidentsError={incidents.error}
          hasPayment={hasPayment}
          approvalPending={approvalPending}
          onApprove={onApprove}
          onReject={onReject}
          memoryPanel={
            <MemoryEvolution
              memory={memory.data}
              loading={memory.loading}
              error={memory.error}
              memoryUpdate={detail.data?.memory_update ?? null}
              incident={detail.data?.incident ?? latest}
              onRetrySync={onRetrySync}
              syncing={syncing}
            />
          }
          learningPanel={
            <LearningTest result={learningResult} onRun={onLearningTest} running={pending === 'learning'} hasLesson={hasLesson} />
          }
        />
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-[1920px] flex-wrap items-center gap-x-6 gap-y-1 px-6 py-3 text-[11px] text-ink-faint">
          <span>Synthetic data: all companies, invoices and payments are synthetic. No real money moves and no messages are sent.</span>
          <span className="ml-auto flex items-center gap-6">
            {tenant ? (
              <>
                <span>{tenant.name}</span>
                <span>
                  Policy <span className="font-mono text-ink-muted">{tenant.policy.policy_id ?? '—'}</span>
                </span>
                <span>
                  Autonomous limit <span className="tabular-nums text-ink-muted">{money(tenant.policy.autonomous_reallocation_limit_cents)}</span>
                </span>
              </>
            ) : null}
            {health.data ? (
              <>
                <span>
                  Env <span className="text-ink-muted">{health.data.app_env}</span>
                </span>
                {health.data.demo_mode ? <span>Demo mode</span> : null}
              </>
            ) : null}
          </span>
        </div>
      </footer>

      <ToastStack toasts={toasts} dismiss={dismiss} />
    </div>
  );
}
