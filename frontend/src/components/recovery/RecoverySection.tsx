import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { FeedbackType, Incident, IncidentDetail, IncidentStatus, Tenant } from '../../types/api';
import { EmptyState, StepRef } from '../ui/EmptyState';
import { InlineError, Spinner } from '../ui/Misc';
import { Panel } from '../ui/Panel';
import { ApprovalPanel } from './ApprovalPanel';
import { ExecutionPanel } from './ExecutionPanel';
import { IncidentOverview } from './IncidentOverview';
import { PolicyPanel } from './PolicyPanel';
import { SandboxComparison } from './SandboxComparison';

type TabKey = 'plans' | 'policy' | 'execution' | 'memory' | 'learning';

const TABS: Array<{ key: TabKey; label: string; needsIncident: boolean }> = [
  { key: 'plans', label: 'Plans & simulation', needsIncident: true },
  { key: 'policy', label: 'Policy & approval', needsIncident: true },
  { key: 'execution', label: 'Execution', needsIncident: true },
  { key: 'memory', label: 'Memory', needsIncident: false },
  { key: 'learning', label: 'Learning test', needsIncident: false },
];

function tabForStatus(status: IncidentStatus | string | null | undefined): TabKey {
  switch (status) {
    case 'AWAITING_APPROVAL':
    case 'REJECTED':
      return 'policy';
    case 'EXECUTING':
    case 'RECOVERED':
      return 'execution';
    case 'MEMORY_UPDATING':
    case 'MEMORY_SYNC_PENDING':
      return 'memory';
    case null:
    case undefined:
      return 'memory';
    default:
      return 'plans';
  }
}

export function RecoverySection({
  tenantId,
  tenants,
  incident,
  detail,
  detailLoading,
  detailError,
  incidentsError,
  hasPayment,
  approvalPending,
  onApprove,
  onReject,
  memoryPanel,
  learningPanel,
}: {
  tenantId: string;
  tenants: Tenant[] | undefined;
  incident: Incident | null;
  detail: IncidentDetail | undefined;
  detailLoading: boolean;
  detailError: Error | null;
  incidentsError: Error | null;
  hasPayment: boolean;
  approvalPending: 'approve' | 'reject' | null;
  onApprove: (approvalId: string, role: string, feedbackType: FeedbackType, note: string) => void;
  onReject: (approvalId: string, role: string, reason: string) => void;
  memoryPanel: ReactNode;
  learningPanel: ReactNode;
}) {
  const inc = detail?.incident ?? incident;
  const approval = detail?.approval ?? null;
  const plans = detail?.plans ?? [];
  const rejected = plans.filter((p) => p.verdict === 'FAIL').length;
  const approvalOpen = !!approval && approval.status === 'PENDING';

  const baseId = useId();
  const [tab, setTab] = useState<TabKey>(() => tabForStatus(inc?.status));
  const tabRefs = useRef<Partial<Record<TabKey, HTMLButtonElement | null>>>({});

  // Auto-select the most relevant tab when the incident (or its state) changes; the user can override until the next change.
  const autoKey = `${inc?.incident_id ?? 'none'}:${inc?.status ?? 'none'}`;
  useEffect(() => {
    setTab(tabForStatus(inc?.status));
  }, [autoKey]);

  const available = TABS.filter((t) => !t.needsIncident || !!inc);
  const active: TabKey = available.some((t) => t.key === tab) ? tab : available[0].key;

  const onTabKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = available.findIndex((t) => t.key === active);
    let next = -1;
    if (e.key === 'ArrowRight') next = (i + 1) % available.length;
    else if (e.key === 'ArrowLeft') next = (i - 1 + available.length) % available.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = available.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const k = available[next].key;
    setTab(k);
    tabRefs.current[k]?.focus();
  };

  const tabId = (k: TabKey) => `${baseId}-tab-${k}`;
  const panelId = (k: TabKey) => `${baseId}-panel-${k}`;

  const panels: Record<TabKey, ReactNode> = {
    plans: inc ? (
      <div className="space-y-3">
        {plans.length ? (
          <div className="flex items-center gap-2 text-xs text-ink-muted">
            <span className="tabular-nums">
              {plans.length} plan{plans.length === 1 ? '' : 's'} simulated in isolated sandboxes
            </span>
            {rejected ? (
              <span className="rounded bg-negative-50 px-1.5 py-px font-medium tabular-nums text-negative-700 ring-1 ring-inset ring-negative-100">
                {rejected} rejected by invariants
              </span>
            ) : null}
          </div>
        ) : null}
        <SandboxComparison plans={plans} selectedPlanId={inc.selected_plan_id} incidentStatus={inc.status} />
      </div>
    ) : null,
    policy: inc ? (
      <div className="space-y-4">
        {approvalOpen && approval ? (
          <ApprovalPanel
            approval={approval}
            plans={plans}
            evidence={detail?.evidence ?? []}
            pending={approvalPending}
            onApprove={(ft, note) => onApprove(approval.approval_id, approval.required_role, ft, note)}
            onReject={(reason) => onReject(approval.approval_id, approval.required_role, reason)}
          />
        ) : null}
        <PolicyPanel incident={inc} policy={detail?.policy ?? null} approval={approval} tenants={tenants} tenantId={tenantId} />
      </div>
    ) : null,
    execution: inc ? <ExecutionPanel execution={detail?.execution ?? null} incident={inc} /> : null,
    memory: memoryPanel,
    learning: learningPanel,
  };

  return (
    <Panel title="Incident workspace" bodyClassName="p-5" right={detailLoading && inc ? <Spinner /> : null}>
      <div className="flex flex-col gap-5">
        {!inc ? (
          incidentsError ? (
            <InlineError error={incidentsError} />
          ) : (
            <EmptyState title="No financial incident yet" compact>
              {hasPayment ? (
                <>
                  The ledger holds the misallocated payment. Press <StepRef n={2}>Submit corrected remittance</StepRef> to start recovery.
                </>
              ) : (
                <>
                  Press <StepRef n={1}>Create incident</StepRef>, then <StepRef n={2}>Submit corrected remittance</StepRef>.
                </>
              )}
            </EmptyState>
          )
        ) : (
          <IncidentOverview
            incident={inc}
            evidence={detail?.evidence ?? []}
            investigation={detail?.investigation ?? null}
            blast={detail?.blast_radius ?? null}
          />
        )}

        {inc && detailError ? <InlineError error={detailError} /> : null}

        <div>
          <div role="tablist" aria-label="Incident workspace" onKeyDown={onTabKey} className="flex gap-1 border-b border-line">
            {available.map((t) => {
              const selected = t.key === active;
              return (
                <button
                  key={t.key}
                  ref={(el) => {
                    tabRefs.current[t.key] = el;
                  }}
                  type="button"
                  role="tab"
                  id={tabId(t.key)}
                  aria-selected={selected}
                  aria-controls={panelId(t.key)}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => setTab(t.key)}
                  className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-[13px] font-medium transition-colors ${
                    selected ? 'border-brand-600 text-ink' : 'border-transparent text-ink-muted hover:text-ink'
                  }`}
                >
                  {t.label}
                  {t.key === 'policy' && approvalOpen ? (
                    <span className="rounded bg-warning-50 px-1.5 py-px text-[10.5px] font-semibold text-warning-700 ring-1 ring-inset ring-warning-100">
                      Needs approval
                    </span>
                  ) : null}
                  {t.key === 'plans' && rejected ? (
                    <span className="rounded bg-negative-50 px-1.5 py-px text-[10.5px] font-semibold tabular-nums text-negative-700 ring-1 ring-inset ring-negative-100">
                      {rejected} failed
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>
          {available.map((t) => (
            <div
              key={t.key}
              role="tabpanel"
              id={panelId(t.key)}
              aria-labelledby={tabId(t.key)}
              tabIndex={0}
              hidden={t.key !== active}
              className="pt-4"
            >
              {panels[t.key]}
            </div>
          ))}
        </div>
      </div>
    </Panel>
  );
}
