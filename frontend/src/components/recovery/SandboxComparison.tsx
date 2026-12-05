import { ArrowRight, Check, ChevronRight, FlaskConical, X } from 'lucide-react';
import { Fragment, useState, type ReactNode } from 'react';
import type { PlanOperation, RecoveryPlan } from '../../types/api';
import { fmtDuration, humanize, money, moneyExact, shortHash } from '../../lib/format';
import { modeTone, verdictTone } from '../../lib/status';
import { Chip } from '../ui/Chip';
import { EmptyState } from '../ui/EmptyState';
import { Mono } from '../ui/Misc';

/** Middle-truncate a long identifier: "sbx_abcdef…7890". */
function midTrunc(s: string | null | undefined, head = 10, tail = 6): string {
  if (!s) return '—';
  return s.length > head + tail + 1 ? `${s.slice(0, head)}…${s.slice(-tail)}` : s;
}

function OpLine({ op, i }: { op: PlanOperation; i: number }) {
  const ids: ReactNode[] = [];
  if (op.allocation_id) ids.push(<Mono key="a">{op.allocation_id}</Mono>);
  if (op.payment_id) ids.push(<Mono key="p">{op.payment_id}</Mono>);
  if (op.invoice_id) ids.push(<Mono key="i">→ {op.invoice_id}</Mono>);
  if (op.collection_action_id) ids.push(<Mono key="c">{op.collection_action_id}</Mono>);
  return (
    <li className="flex gap-2 text-[12px]" title={op.reason ?? undefined}>
      <span className="w-4 shrink-0 text-right tabular-nums text-ink-faint">{i + 1}.</span>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <span className="font-medium text-ink">{humanize(op.type)}</span>
          {typeof op.amount_cents === 'number' ? <span className="tabular-nums text-ink-muted">{money(op.amount_cents)}</span> : null}
        </div>
        {ids.length ? <div className="flex flex-wrap gap-x-2 text-ink-faint">{ids}</div> : null}
        {op.reason ? <div className="truncate text-[11.5px] text-ink-faint">{op.reason}</div> : null}
      </div>
    </li>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 py-[3px] text-[12px]">
      <span className="truncate text-ink-faint">{label}</span>
      <span className="flex shrink-0 items-center gap-1.5 tabular-nums">{children}</span>
    </div>
  );
}

function BeforeAfter({ label, before, after, highlight }: { label: string; before: ReactNode; after: ReactNode; highlight?: 'red' | 'green' | null }) {
  return (
    <Row label={label}>
      <span className="text-ink-muted">{before}</span>
      <ArrowRight className="h-3 w-3 text-ink-dim" aria-hidden />
      <span className={highlight === 'red' ? 'font-medium text-negative-700' : highlight === 'green' ? 'font-medium text-positive-700' : 'text-ink'}>
        {after}
      </span>
    </Row>
  );
}

function DetailBlock({ title, right, children }: { title: string; right?: ReactNode; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <h5 className="text-[12px] font-semibold text-ink-muted">{title}</h5>
        {right ? <span className="text-[11.5px]">{right}</span> : null}
      </div>
      {children}
    </div>
  );
}

function PlanDetails({ plan }: { plan: RecoveryPlan }) {
  const d = plan.diff;
  return (
    <div className="space-y-4 px-4 pb-4 pt-1">
      {plan.rationale ? <p className="max-w-4xl text-[12.5px] leading-relaxed text-ink-muted">{plan.rationale}</p> : null}

      <div className="grid grid-cols-3 gap-6">
        <DetailBlock title={`Operations (${(plan.operations ?? []).length})`}>
          <ol className="space-y-1.5">
            {(plan.operations ?? []).map((op, i) => (
              <OpLine key={i} op={op} i={i} />
            ))}
          </ol>
        </DetailBlock>

        <DetailBlock title="Invariants">
          {(plan.validation_results ?? []).length ? (
            <ul className="space-y-1">
              {(plan.validation_results ?? []).map((v) => (
                <li key={v.code} className="flex items-start gap-1.5 text-[12px]" title={v.detail ?? v.description}>
                  {v.passed ? (
                    <Check className="mt-[2px] h-3.5 w-3.5 shrink-0 text-positive-600" aria-label="passed" />
                  ) : (
                    <X
                      className={`mt-[2px] h-3.5 w-3.5 shrink-0 ${
                        v.severity === 'HARD' ? 'text-negative-600' : v.severity === 'APPROVAL' ? 'text-warning-600' : 'text-neutral-500'
                      }`}
                      aria-label="failed"
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className={`truncate ${v.passed ? 'text-ink-muted' : 'text-ink'}`}>{v.description || humanize(v.code)}</span>
                      {!v.passed ? (
                        <Chip tone={v.severity === 'HARD' ? 'red' : v.severity === 'APPROVAL' ? 'amber' : 'gray'} className="ml-auto">
                          {v.severity}
                        </Chip>
                      ) : null}
                    </div>
                    {!v.passed && v.detail ? <div className="text-[11.5px] text-ink-faint">{v.detail}</div> : null}
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-[12px] text-ink-faint">Validation pending…</div>
          )}
        </DetailBlock>

        {d ? (
          <DetailBlock title="Simulated outcome">
            <BeforeAfter
              label="Cash"
              before={money(d.cash_before_cents)}
              after={money(d.cash_after_cents)}
              highlight={d.cash_after_cents !== d.cash_before_cents ? 'red' : null}
            />
            <BeforeAfter label="Accounts receivable" before={money(d.ar_before_cents)} after={money(d.ar_after_cents)} />
            <BeforeAfter label="Unapplied cash" before={money(d.unapplied_before_cents)} after={money(d.unapplied_after_cents)} />
            <Row label="Payment allocated after">
              <span
                className={
                  plan.verdict === 'FAIL' && d.payment_allocated_after_cents > d.cash_after_cents ? 'font-medium text-negative-700' : 'text-ink'
                }
              >
                {money(d.payment_allocated_after_cents)}
              </span>
            </Row>
            <BeforeAfter
              label="Forecast (weighted)"
              before={money(d.forecast_before_weighted_cents)}
              after={money(d.forecast_after_weighted_cents)}
              highlight={d.forecast_after_weighted_cents > d.forecast_before_weighted_cents ? 'green' : null}
            />
            <Row label="External cash movement">
              <span className={d.external_cash_movement_cents !== 0 ? 'font-medium text-warning-700' : 'text-ink'}>
                {money(d.external_cash_movement_cents)}
              </span>
            </Row>
            {d.invoices?.length ? (
              <div className="mt-1.5 space-y-0.5 border-t border-line pt-1.5">
                {(d.invoices ?? []).map((inv) => (
                  <div key={inv.invoice_id} className="flex items-center justify-between gap-2 text-[12px]">
                    <Mono className="text-ink-muted">{inv.invoice_id}</Mono>
                    <span className="flex items-center gap-1 tabular-nums">
                      <span className="text-ink-faint">
                        {humanize(inv.before.status)} {money(inv.before.outstanding_amount_cents)}
                      </span>
                      <ArrowRight className="h-3 w-3 text-ink-dim" aria-hidden />
                      <span className="text-ink">
                        {humanize(inv.after.status)} {money(inv.after.outstanding_amount_cents)}
                      </span>
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
            {d.collections?.length ? (
              <div className="mt-1 space-y-0.5">
                {(d.collections ?? []).map((c) => (
                  <div key={c.collection_action_id} className="flex items-center justify-between gap-2 text-[12px]">
                    <Mono className="truncate text-ink-muted">{c.collection_action_id}</Mono>
                    <span className="flex shrink-0 items-center gap-1">
                      <span className="text-ink-faint">{c.before}</span>
                      <ArrowRight className="h-3 w-3 text-ink-dim" aria-hidden />
                      <span className={c.after === 'CANCELED' ? 'text-positive-700' : 'text-ink'}>{c.after}</span>
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
            {d.journal_entries_added?.length ? (
              <div className="mt-1 text-[11.5px] text-ink-faint">
                {d.journal_entries_added.length} journal entr{d.journal_entries_added.length === 1 ? 'y' : 'ies'} added:{' '}
                {(d.journal_entries_added ?? []).map((j) => humanize(j.entry_type)).join(', ')}
              </div>
            ) : null}
          </DetailBlock>
        ) : (
          <div />
        )}
      </div>

      <dl className="grid grid-cols-[repeat(auto-fit,minmax(170px,1fr))] gap-x-6 gap-y-2 border-t border-line pt-3 text-[12px]">
        <div>
          <dt className="text-ink-faint">Simulation</dt>
          <dd className="flex items-center gap-1.5">
            <Mono className="text-ink-muted">{plan.simulation_provider}</Mono>
            <Chip tone={modeTone(plan.simulation_mode)}>{plan.simulation_mode}</Chip>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Sandbox ID</dt>
          <dd>
            <Mono className="break-all text-ink">{plan.sandbox_id ?? '—'}</Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Baseline ID</dt>
          <dd>
            <Mono className="break-all text-ink-muted">{plan.baseline_id ?? '—'}</Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Duration</dt>
          <dd className="tabular-nums text-ink">{fmtDuration(plan.execution_duration_ms)}</dd>
        </div>
        <div>
          <dt className="text-ink-faint">Source</dt>
          <dd>
            <Mono className="text-ink-muted">{plan.source}</Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Base snapshot</dt>
          <dd>
            <Mono className="text-ink-muted" title={plan.base_snapshot_hash}>
              {shortHash(plan.base_snapshot_hash, 14)}
            </Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Plan hash</dt>
          <dd>
            <Mono className="text-ink-muted" title={plan.plan_hash}>
              {shortHash(plan.plan_hash, 14)}
            </Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Result hash</dt>
          <dd>
            <Mono className="text-ink-muted" title={plan.result_state_hash ?? undefined}>
              {shortHash(plan.result_state_hash, 14)}
            </Mono>
          </dd>
        </div>
        <div>
          <dt className="text-ink-faint">Authoritative re-execution</dt>
          <dd>
            {plan.authoritative_check?.reexecuted ? (
              plan.authoritative_check.result_hash_match ? (
                <span className="flex items-center gap-1 text-positive-700">
                  <Check className="h-3 w-3" aria-hidden /> Hash match
                </span>
              ) : (
                <span className="flex items-center gap-1 text-negative-700">
                  <X className="h-3 w-3" aria-hidden /> Hash mismatch
                </span>
              )
            ) : (
              <span className="text-ink-faint">Not re-executed</span>
            )}
          </dd>
        </div>
      </dl>

      {plan.requires_approval && plan.approval_reasons?.length ? (
        <div className="rounded-md bg-warning-50 px-3 py-2 text-[12px] text-warning-700">
          <div className="font-semibold">Requires approval</div>
          <ul className="mt-0.5 list-disc space-y-0.5 pl-4 leading-snug">
            {(plan.approval_reasons ?? []).map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function PlanRow({ plan, selected }: { plan: RecoveryPlan; selected: boolean }) {
  const [open, setOpen] = useState(false);
  const executed = plan.status === 'EXECUTED';
  const local = plan.simulation_mode === 'LOCAL';
  const passed = (plan.validation_results ?? []).filter((v) => v.passed).length;
  const total = (plan.validation_results ?? []).length;
  const failedCount = total - passed;
  const detailsId = `plan-details-${plan.plan_id}`;
  const rowBg = selected ? 'bg-brand-50/40' : open ? 'bg-raised' : 'hover:bg-raised';
  const edge = selected ? 'border-l-2 border-l-brand-600' : 'border-l-2 border-l-transparent';

  return (
    <Fragment>
      <tr className={`border-t border-line align-top ${rowBg}`}>
        <td className={`py-2.5 pl-3 pr-3 ${edge}`}>
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            aria-controls={detailsId}
            className="flex w-full items-start gap-2 rounded-md text-left"
          >
            <ChevronRight className={`mt-0.5 h-4 w-4 shrink-0 text-ink-faint transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden />
            <span className="min-w-0">
              <span className="block truncate text-[13px] font-semibold text-ink" title={plan.strategy_name}>
                {plan.strategy_name}
              </span>
              <span className="flex items-center gap-2 text-[11.5px] text-ink-faint">
                <span>Plan {plan.label}</span>
                <span>{humanize(plan.status)}</span>
                {selected ? <span className="font-medium text-brand-700">{executed ? 'Executed' : 'Selected'}</span> : null}
              </span>
            </span>
          </button>
        </td>
        <td className="px-3 py-2.5">
          <Chip tone={verdictTone(plan.verdict)} size="sm">
            {plan.verdict ?? 'PENDING'}
          </Chip>
        </td>
        <td className="px-3 py-2.5 text-[12.5px] tabular-nums">
          {total ? (
            <span className={plan.hard_failures > 0 ? 'text-negative-700' : failedCount > 0 ? 'text-warning-700' : 'text-ink'}>
              {passed}/{total} pass
            </span>
          ) : (
            <span className="text-ink-faint">Pending</span>
          )}
          {plan.hard_failures > 0 ? (
            <div className="text-[11.5px] text-negative-700">
              {plan.hard_failures} hard failure{plan.hard_failures === 1 ? '' : 's'}
            </div>
          ) : null}
        </td>
        <td className="px-3 py-2.5">
          <div className="flex items-center gap-1.5">
            <Chip tone={modeTone(plan.simulation_mode)}>{plan.simulation_mode}</Chip>
            <Mono className="truncate text-ink-muted">{plan.simulation_provider}</Mono>
          </div>
          {local ? <div className="mt-0.5 text-[11.5px] text-warning-700">LOCAL subprocess, not Archil</div> : null}
          {plan.sandbox_error ? (
            <div className="mt-0.5 max-w-[260px] truncate text-[11.5px] text-negative-700" title={plan.sandbox_error}>
              Sandbox error: {plan.sandbox_error}
            </div>
          ) : null}
        </td>
        <td className="px-3 py-2.5">
          <Mono className="text-ink" title={plan.sandbox_id ?? undefined}>
            {midTrunc(plan.sandbox_id)}
          </Mono>
        </td>
        <td
          className="px-3 py-2.5 text-right text-[12.5px] tabular-nums text-ink"
          title={plan.cost_breakdown?.map((c) => `${c.item}: ${moneyExact(c.cents)}`).join('\n')}
        >
          {moneyExact(plan.estimated_cost_cents)}
        </td>
        <td className="py-2.5 pl-3 pr-4 text-[12.5px]">
          {plan.requires_approval ? <span className="text-warning-700">Required</span> : <span className="text-ink-muted">Not required</span>}
        </td>
      </tr>
      {open ? (
        <tr id={detailsId} className={selected ? 'bg-brand-50/40' : 'bg-raised'}>
          <td colSpan={7} className={`p-0 ${edge}`}>
            <PlanDetails plan={plan} />
          </td>
        </tr>
      ) : null}
    </Fragment>
  );
}

export function SandboxComparison({ plans, selectedPlanId, incidentStatus }: { plans: RecoveryPlan[]; selectedPlanId: string | null; incidentStatus: string }) {
  if (!plans.length) {
    const early = ['DETECTED', 'INVESTIGATING', 'IMPACT_TRACED', 'PLANNING'].includes(incidentStatus);
    return (
      <div className="rounded-lg border border-dashed border-linestrong">
        <EmptyState icon={<FlaskConical className="h-5 w-5" />} title={early ? 'Generating candidate recovery plans…' : 'No recovery plans were produced'} compact>
          Each plan runs in an isolated sandbox and is validated before anything touches the ledger.
        </EmptyState>
      </div>
    );
  }
  const sorted = [...plans].sort((a, b) => a.label.localeCompare(b.label));
  return (
    <div className="overflow-x-auto rounded-lg border border-line bg-panel">
      <table className="w-full border-collapse text-left">
        <thead className="bg-raised text-[12px] text-ink-faint">
          <tr>
            <th scope="col" className="py-2 pl-[calc(0.75rem+2px)] pr-3 font-medium">
              Plan
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Verdict
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Invariants
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Simulation
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Sandbox ID
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              Est. cost
            </th>
            <th scope="col" className="py-2 pl-3 pr-4 font-medium">
              Approval
            </th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((p) => (
            <PlanRow
              key={p.plan_id}
              plan={p}
              selected={p.plan_id === selectedPlanId || p.status === 'EXECUTED' || (p.status === 'SELECTED' && !selectedPlanId)}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}
