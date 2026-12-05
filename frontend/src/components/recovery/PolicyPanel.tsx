import type { Approval, DecisionGateResult, Incident, PolicyEvaluation, Tenant } from '../../types/api';
import { fmtDateTime, humanize, money } from '../../lib/format';
import { Chip } from '../ui/Chip';
import { modeTone } from '../../lib/status';
import { Mono } from '../ui/Misc';
import { SubCard } from '../ui/Panel';

function decisionTone(d: string | null | undefined) {
  if (d === 'AUTO_EXECUTE') return 'green' as const;
  if (d === 'DENY') return 'red' as const;
  if (d) return 'amber' as const;
  return 'gray' as const;
}

function TenantLimitRow({ tenant, amount, current }: { tenant: Tenant; amount: number; current: boolean }) {
  const limit = tenant.policy.autonomous_reallocation_limit_cents;
  const within = amount <= limit;
  const scale = Math.max(limit, amount, 1);
  // Integer percentages for bar widths (display only).
  const limitPct = Math.round((limit * 100) / scale);
  const amountPct = Math.round((amount * 100) / scale);
  return (
    <div className={`py-2 ${current ? '' : 'opacity-80'}`}>
      <div className="flex items-center gap-2 text-xs">
        <span className="font-medium text-ink">{tenant.name.split(' ')[0]}</span>
        <Chip tone={tenant.profile === 'AUTONOMY' ? 'blue' : 'slate'}>{tenant.profile}</Chip>
        {current ? <span className="text-[11px] text-ink-faint">This tenant</span> : null}
        <span className={`ml-auto text-[11.5px] font-medium ${within ? 'text-positive-700' : 'text-warning-700'}`}>
          {within ? 'Auto-executes' : `Asks ${tenant.policy.approver_role}`}
        </span>
      </div>
      <div className="relative mt-1.5 h-1.5 rounded bg-sunken">
        <div className="absolute inset-y-0 left-0 rounded bg-neutral-100" style={{ width: `${limitPct}%` }} />
        <div
          className={`absolute -top-[3px] h-3 w-0.5 rounded ${within ? 'bg-positive-500' : 'bg-warning-500'}`}
          style={{ left: `calc(${amountPct}% - 1px)` }}
          aria-hidden
        />
      </div>
      <div className="mt-1 flex justify-between text-[11px] tabular-nums text-ink-faint">
        <span>
          Autonomous limit <span className="text-ink-muted">{money(limit)}</span>
        </span>
        <span>
          Incident <span className={within ? 'text-positive-700' : 'text-warning-700'}>{money(amount)}</span>
        </span>
      </div>
    </div>
  );
}

function pct(p: number | undefined) {
  return p === undefined || p === null ? '—' : `${(p * 100).toFixed(1)}%`;
}

function ProbBar({ label, value, strong }: { label: string; value: number | undefined; strong?: boolean }) {
  const w = value === undefined || value === null ? 0 : Math.round(Math.min(Math.max(value, 0), 1) * 100);
  return (
    <div className="flex items-center gap-2 text-[11.5px]">
      <span className={`w-36 shrink-0 truncate ${strong ? 'text-ink' : 'text-ink-muted'}`} title={label}>
        {label}
      </span>
      <div className="relative h-1.5 flex-1 rounded bg-sunken">
        <div className={`absolute inset-y-0 left-0 rounded ${strong ? 'bg-brand-500' : 'bg-info-500/60'}`} style={{ width: `${w}%` }} />
      </div>
      <span className="w-12 text-right tabular-nums text-ink">{pct(value)}</span>
    </div>
  );
}

function DecisionGateCard({ gate }: { gate: DecisionGateResult }) {
  if (!gate.evaluated) {
    return (
      <div className="mt-3 border-t border-line pt-3 text-[11.5px] text-ink-faint">
        Gemini Decision 1 risk gate: <span className="text-ink-muted">{gate.mode}</span>
        {gate.detail ? <span className="mt-0.5 block">{gate.detail}</span> : null}
      </div>
    );
  }
  const probs = Object.entries(gate.route_probabilities ?? {}).sort((a, b) => b[1] - a[1]);
  return (
    <div className="mt-3 border-t border-line pt-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-xs font-medium text-ink">Gemini Decision 1 risk gate</span>
        <Chip tone={modeTone(gate.mode)}>{gate.mode}</Chip>
        <Mono className="truncate text-[11px] text-ink-faint" title={gate.model ?? gate.provider}>
          {gate.model ?? gate.provider}
        </Mono>
        {gate.latency_ms !== undefined ? (
          <span className="ml-auto text-[11px] tabular-nums text-ink-faint">{gate.latency_ms} ms</span>
        ) : null}
      </div>
      <div className="space-y-1.5">
        <ProbBar label="Within policy" value={gate.within_policy_probability} strong />
        {probs.map(([k, v]) => (
          <ProbBar key={k} label={`Route: ${humanize(k)}`} value={v} strong={k === gate.route} />
        ))}
      </div>
      <div className="mt-2 text-[11.5px]">
        <span className="mr-1 text-ink-faint">
          Route <Mono className="text-ink">{gate.route ?? '—'}</Mono>.
        </span>
        {gate.escalated ? (
          <span className="text-warning-700">Escalated to human approval: {gate.escalation_reason}</span>
        ) : (
          <span className="text-ink-muted">Did not change the deterministic decision.</span>
        )}
      </div>
      {gate.calibration_note ? <p className="mt-1 text-[11px] leading-snug text-ink-muted">{gate.calibration_note}</p> : null}
    </div>
  );
}

export function PolicyPanel({
  incident,
  policy,
  approval,
  tenants,
  tenantId,
}: {
  incident: Incident;
  policy: PolicyEvaluation | null;
  approval: Approval | null;
  tenants: Tenant[] | undefined;
  tenantId: string;
}) {
  const amount = approval?.amount_cents ?? incident.misallocated_amount_cents;
  const decided = approval && approval.status !== 'PENDING';
  const approvedOk = decided && (approval.status === 'APPROVED' || approval.status === 'CONSUMED');
  return (
    <SubCard
      title="Policy decision"
      right={
        policy ? (
          <Chip tone={decisionTone(policy.decision)} size="sm">
            {humanize(policy.decision)}
          </Chip>
        ) : null
      }
    >
      {policy ? (
        <>
          {policy.reasons?.length ? (
            <ul className="list-disc space-y-1 pl-4 text-[12px] text-ink-muted marker:text-ink-dim">
              {policy.reasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          ) : null}
          {policy.selection_explanation ? (
            <div className="mt-3 text-[12px]">
              <div className="mb-0.5 text-xs font-medium text-ink">Plan selection</div>
              {typeof policy.selection_explanation === 'string' ? (
                <div className="text-ink-muted">{policy.selection_explanation}</div>
              ) : (
                <>
                  {policy.selection_explanation.explanation ? (
                    <div className="text-ink-muted">{policy.selection_explanation.explanation}</div>
                  ) : null}
                  {policy.selection_explanation.rejected?.length ? (
                    <ul className="mt-1 space-y-0.5 text-[11.5px] text-ink-faint">
                      {policy.selection_explanation.rejected.map((r, i) => (
                        <li key={i}>Rejected: {r}</li>
                      ))}
                    </ul>
                  ) : null}
                </>
              )}
            </div>
          ) : null}
          {policy.decision_gate ? <DecisionGateCard gate={policy.decision_gate} /> : null}
          {policy.tenant_policy?.policy_id ? (
            <div className="mt-2 text-[11px] text-ink-faint">
              Evaluated against <Mono className="text-ink-muted">{policy.tenant_policy.policy_id}</Mono>
              {policy.tenant_policy.version !== undefined ? ` v${policy.tenant_policy.version}` : ''}
            </div>
          ) : null}
          {policy.preferences_retrieved?.length ? (
            <div className="mt-3">
              <div className="mb-1 text-xs font-medium text-ink">Preferences retrieved</div>
              <ul className="space-y-1">
                {policy.preferences_retrieved.map((p) => (
                  <li key={p.memory_id} className="text-[11.5px] text-ink-muted">
                    {p.content}
                    {p.advisory_only ? <span className="ml-1.5 text-[11px] text-ink-faint">(advisory only, cannot authorize)</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : (
        <div className="text-xs text-ink-faint">Policy is evaluated after sandbox validation.</div>
      )}

      {decided ? (
        <div
          className={`mt-3 rounded-md px-3 py-2 text-[11.5px] ring-1 ring-inset ${
            approvedOk ? 'bg-positive-50 text-positive-700 ring-positive-100' : 'bg-negative-50 text-negative-700 ring-negative-100'
          }`}
        >
          Approval <Mono>{approval.approval_id}</Mono> {humanize(approval.status).toLowerCase()}
          {approval.decided_by ? <> by {approval.decided_by}</> : null}
          {approval.decided_at ? <> at {fmtDateTime(approval.decided_at)}</> : null}
          {approval.feedback_type ? <span className="block text-[11px] opacity-80">{humanize(approval.feedback_type)}</span> : null}
        </div>
      ) : null}

      {tenants && tenants.length > 0 ? (
        <div className="mt-3 border-t border-line pt-3">
          <div className="text-xs font-medium text-ink">Why acme auto-executes but borealis asks</div>
          <div className="divide-y divide-line">
            {tenants.map((t) => (
              <TenantLimitRow key={t.tenant_id} tenant={t} amount={amount} current={t.tenant_id === tenantId} />
            ))}
          </div>
          <p className="mt-1 text-[11px] text-ink-faint">
            Same evidence and plan; only the autonomous reallocation limit differs. Refunds and ambiguous evidence can also require
            approval.
          </p>
        </div>
      ) : null}
    </SubCard>
  );
}
