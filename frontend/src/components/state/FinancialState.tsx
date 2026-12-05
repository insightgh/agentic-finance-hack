import { ArrowRight, Landmark } from 'lucide-react';
import { useMemo } from 'react';
import type {
  Allocation,
  CollectionAction,
  DependencyNodeStatus,
  Invoice,
  Ledger,
  Payment,
} from '../../types/api';
import { fmtDate, fmtDateTime, fmtPercentBps, humanize, money, moneyDelta, truncateMiddle } from '../../lib/format';
import { flashClass, invoiceStatusTone, nodeTone, paymentStatusTone, type Tone } from '../../lib/status';
import { useRowFlashes } from '../../hooks/useFlash';
import { Chip, Dot } from '../ui/Chip';
import { EmptyState } from '../ui/EmptyState';
import { InlineError, Mono, Spinner } from '../ui/Misc';
import { Panel, SectionLabel } from '../ui/Panel';
import { ForecastChart } from './ForecastChart';

type StatusMap = Map<string, DependencyNodeStatus>;

function graphTone(statusMap: StatusMap, id: string): Tone | null {
  const s = statusMap.get(id);
  if (!s) return null;
  const t = nodeTone(s);
  return t === 'slate' ? null : t;
}

/** Flash colour: repaired -> green, affected/invalidated -> red, otherwise neutral blue. */
function changeTone(statusMap: StatusMap, id: string, fallback: Tone = 'blue'): Tone {
  const s = statusMap.get(id);
  if (s === 'repaired') return 'green';
  if (s === 'affected' || s === 'invalidated') return 'red';
  return fallback;
}

function GraphDot({ statusMap, id }: { statusMap: StatusMap; id: string }) {
  const tone = graphTone(statusMap, id);
  if (!tone) return <span className="inline-block h-2 w-2" />;
  return (
    <span title={`Dependency graph: ${statusMap.get(id)}`}>
      <Dot tone={tone} />
    </span>
  );
}

function rowBorder(statusMap: StatusMap, id: string): string {
  const s = statusMap.get(id);
  if (s === 'affected' || s === 'invalidated') return 'shadow-[inset_2px_0_0_0_rgba(214,58,47,0.9)]';
  if (s === 'repaired') return 'shadow-[inset_2px_0_0_0_rgba(30,154,105,0.9)]';
  if (s === 'pending') return 'shadow-[inset_2px_0_0_0_rgba(220,124,18,0.9)]';
  return '';
}

/** Ledger table chrome: raised header row, hairline row dividers, right-aligned tabular money. */
const TABLE = 'w-full table-fixed text-xs';
const THEAD_ROW = 'bg-raised text-left text-[11px] font-medium text-ink-faint';
const TH = 'px-2 py-1.5 font-medium first:rounded-l last:rounded-r';
const TD = 'px-2 py-1.5 align-top';
const ROW = 'border-t border-line';
const SUB = 'text-[11px] text-ink-faint';

function Empty({ children }: { children: string }) {
  return <div className="px-2 py-2 text-xs text-ink-faint">{children}</div>;
}

function InvoicesTable({ invoices, statusMap, resetKey }: { invoices: Invoice[]; statusMap: StatusMap; resetKey: string }) {
  const flashes = useRowFlashes(
    invoices,
    (i) => i.invoice_id,
    (i) => `${i.outstanding_amount_cents}|${i.status}|${i.version}|${statusMap.get(i.invoice_id) ?? ''}`,
    resetKey,
  );
  if (!invoices.length) return <Empty>No invoices.</Empty>;
  return (
    <table className={TABLE}>
      <colgroup>
        <col className="w-6" />
        <col />
        <col className="w-[28%]" />
        <col className="w-[18%]" />
        <col className="w-[20%]" />
      </colgroup>
      <thead>
        <tr className={THEAD_ROW}>
          <th className={TH} aria-label="Graph status" />
          <th className={TH}>Invoice</th>
          <th className={`${TH} text-right`}>Outstanding</th>
          <th className={TH}>Due</th>
          <th className={`${TH} text-right`}>Status</th>
        </tr>
      </thead>
      <tbody>
        {invoices.map((inv) => {
          const flash = flashes[inv.invoice_id] ? flashClass(changeTone(statusMap, inv.invoice_id)) : '';
          return (
            <tr
              key={inv.invoice_id}
              className={`${ROW} ${flash} ${rowBorder(statusMap, inv.invoice_id)}`}
              title={`${inv.customer_name} (${inv.customer_id}), issued ${fmtDate(inv.issue_date)}, version ${inv.version}`}
            >
              <td className={`${TD} pt-2`}>
                <GraphDot statusMap={statusMap} id={inv.invoice_id} />
              </td>
              <td className={`${TD} truncate`}>
                <Mono className="text-ink" title={inv.invoice_id}>{truncateMiddle(inv.invoice_id, 20)}</Mono>
                <div className={`truncate ${SUB}`}>{inv.customer_name}</div>
              </td>
              <td className={`${TD} text-right tabular-nums`}>
                <div className={inv.outstanding_amount_cents > 0 ? 'font-medium text-ink' : 'text-ink-faint'}>
                  {money(inv.outstanding_amount_cents)}
                </div>
                <div className={SUB}>of {money(inv.original_amount_cents)}</div>
              </td>
              <td className={`${TD} truncate text-ink-muted`}>
                {fmtDate(inv.due_date, true)}
                {inv.days_past_due > 0 ? <div className="text-[11px] text-negative-600">{inv.days_past_due}d late</div> : null}
              </td>
              <td className={`${TD} text-right`}>
                <Chip tone={invoiceStatusTone(inv.status)}>{inv.status === 'PARTIALLY_PAID' ? 'Partial' : humanize(inv.status)}</Chip>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function PaymentsList({ payments, statusMap, resetKey }: { payments: Payment[]; statusMap: StatusMap; resetKey: string }) {
  const flashes = useRowFlashes(
    payments,
    (p) => p.payment_id,
    (p) => `${p.allocated_cents}|${p.unapplied_cents}|${p.status}|${statusMap.get(p.payment_id) ?? ''}`,
    resetKey,
  );
  if (!payments.length) return <Empty>No payments received yet.</Empty>;
  return (
    <table className={TABLE}>
      <colgroup>
        <col className="w-6" />
        <col />
        <col className="w-[20%]" />
        <col className="w-[20%]" />
        <col className="w-[20%]" />
      </colgroup>
      <thead>
        <tr className={THEAD_ROW}>
          <th className={TH} aria-label="Graph status" />
          <th className={TH}>Payment</th>
          <th className={`${TH} text-right`}>Amount</th>
          <th className={`${TH} text-right`}>Unapplied</th>
          <th className={`${TH} text-right`}>Status</th>
        </tr>
      </thead>
      <tbody>
        {payments.map((p) => {
          const flash = flashes[p.payment_id] ? flashClass(changeTone(statusMap, p.payment_id)) : '';
          return (
            <tr key={p.payment_id} className={`${ROW} ${flash} ${rowBorder(statusMap, p.payment_id)}`}>
              <td className={`${TD} pt-2`}>
                <GraphDot statusMap={statusMap} id={p.payment_id} />
              </td>
              <td className={`${TD} truncate`}>
                <Mono className="text-ink" title={p.payment_id}>{truncateMiddle(p.payment_id, 20)}</Mono>
                <div className={`truncate ${SUB}`}>{p.customer_id}</div>
                {p.original_memo ? (
                  <div className="truncate text-[11px] italic text-ink-faint" title={p.original_memo}>
                    Memo: “{p.original_memo}”
                  </div>
                ) : null}
              </td>
              <td className={`${TD} text-right tabular-nums`}>
                <div className="font-medium text-ink">{money(p.amount_cents)}</div>
                <div className={SUB}>{money(p.allocated_cents)} applied</div>
              </td>
              <td className={`${TD} text-right tabular-nums ${p.unapplied_cents > 0 ? 'font-medium text-warning-700' : 'text-ink-faint'}`}>
                {money(p.unapplied_cents)}
              </td>
              <td className={`${TD} text-right`}>
                <Chip tone={paymentStatusTone(p.status)}>{humanize(p.status)}</Chip>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function AllocationsList({
  allocations,
  statusMap,
  resetKey,
}: {
  allocations: Allocation[];
  statusMap: StatusMap;
  resetKey: string;
}) {
  const flashes = useRowFlashes(
    allocations,
    (a) => a.allocation_id,
    (a) => `${a.status}|${a.reversed_by ?? ''}|${statusMap.get(a.allocation_id) ?? ''}`,
    resetKey,
  );
  if (!allocations.length) return <Empty>No allocations.</Empty>;
  return (
    <table className={TABLE}>
      <colgroup>
        <col className="w-6" />
        <col />
        <col className="w-[18%]" />
        <col className="w-[18%]" />
        <col className="w-[20%]" />
      </colgroup>
      <thead>
        <tr className={THEAD_ROW}>
          <th className={TH} aria-label="Graph status" />
          <th className={TH}>Payment to invoice</th>
          <th className={TH}>Kind</th>
          <th className={TH}>Status</th>
          <th className={`${TH} text-right`}>Amount</th>
        </tr>
      </thead>
      <tbody>
        {allocations.map((a) => {
          const reversed = a.status === 'REVERSED';
          const fallback: Tone = reversed || a.incident_id ? 'green' : 'blue';
          const flash = flashes[a.allocation_id] ? flashClass(changeTone(statusMap, a.allocation_id, fallback)) : '';
          return (
            <tr
              key={a.allocation_id}
              className={`${ROW} ${flash} ${rowBorder(statusMap, a.allocation_id)}`}
              title={`${a.allocation_id}, created by ${a.created_by}`}
            >
              <td className={`${TD} pt-2`}>
                <GraphDot statusMap={statusMap} id={a.allocation_id} />
              </td>
              <td className={`${TD} min-w-0`}>
                <span
                  className={`flex min-w-0 items-center gap-1 ${reversed ? 'text-ink-faint line-through decoration-negative-500/70' : 'text-ink'}`}
                >
                  <Mono title={a.payment_id}>{truncateMiddle(a.payment_id, 14)}</Mono>
                  <ArrowRight className="h-3 w-3 shrink-0 text-ink-dim" aria-label="applied to" />
                  <Mono title={a.invoice_id}>{truncateMiddle(a.invoice_id, 14)}</Mono>
                </span>
                {reversed && a.reversed_by ? (
                  <div className="truncate text-[11px] text-negative-600">
                    Reversed by <Mono title={a.reversed_by}>{truncateMiddle(a.reversed_by, 16)}</Mono>
                  </div>
                ) : null}
                {a.reversal_of ? (
                  <div className={`truncate ${SUB}`}>
                    Reversal of <Mono title={a.reversal_of}>{truncateMiddle(a.reversal_of, 16)}</Mono>
                    {a.incident_id ? (
                      <>
                        {' '}for <Mono title={a.incident_id}>{truncateMiddle(a.incident_id, 16)}</Mono>
                      </>
                    ) : null}
                  </div>
                ) : null}
              </td>
              <td className={TD}>
                <Chip tone={a.kind === 'REVERSAL' ? 'amber' : 'slate'}>{humanize(a.kind)}</Chip>
              </td>
              <td className={TD}>
                <Chip tone={reversed ? 'gray' : a.status === 'ACTIVE' ? 'blue' : 'slate'}>{humanize(a.status)}</Chip>
              </td>
              <td className={`${TD} text-right tabular-nums ${reversed ? 'text-ink-faint line-through' : 'text-ink'}`}>
                {a.kind === 'REVERSAL' ? '−' : ''}
                {money(a.amount_cents)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function CollectionsList({
  actions,
  statusMap,
  resetKey,
}: {
  actions: CollectionAction[];
  statusMap: StatusMap;
  resetKey: string;
}) {
  const flashes = useRowFlashes(
    actions,
    (c) => c.collection_action_id,
    (c) => `${c.status}|${c.canceled_by_incident ?? ''}|${statusMap.get(c.collection_action_id) ?? ''}`,
    resetKey,
  );
  if (!actions.length) return <Empty>No collection actions queued.</Empty>;
  return (
    <table className={TABLE}>
      <colgroup>
        <col className="w-6" />
        <col />
        <col className="w-[22%]" />
        <col className="w-[18%]" />
        <col className="w-[18%]" />
      </colgroup>
      <thead>
        <tr className={THEAD_ROW}>
          <th className={TH} aria-label="Graph status" />
          <th className={TH}>Action</th>
          <th className={TH}>Scheduled</th>
          <th className={`${TH} text-right`}>Amount</th>
          <th className={`${TH} text-right`}>Status</th>
        </tr>
      </thead>
      <tbody>
        {actions.map((c) => {
          const canceled = c.status === 'CANCELED';
          const fallback: Tone = canceled ? 'green' : c.status === 'PENDING' ? 'red' : 'blue';
          const flash = flashes[c.collection_action_id] ? flashClass(changeTone(statusMap, c.collection_action_id, fallback)) : '';
          return (
            <tr
              key={c.collection_action_id}
              className={`${ROW} ${c.status === 'PENDING' ? 'bg-warning-50/60' : ''} ${flash} ${rowBorder(statusMap, c.collection_action_id)}`}
              title={`${c.collection_action_id}, created by ${c.created_by}`}
            >
              <td className={`${TD} pt-2`}>
                <GraphDot statusMap={statusMap} id={c.collection_action_id} />
              </td>
              <td className={`${TD} min-w-0`}>
                <div className={`truncate ${canceled ? 'text-ink-faint line-through' : 'text-ink'}`}>
                  {humanize(c.action_type)}
                </div>
                <div className={`truncate ${SUB}`}>
                  <Mono title={c.invoice_id}>{truncateMiddle(c.invoice_id, 20)}</Mono>
                </div>
                {c.message_preview ? (
                  <div
                    className={`truncate text-[11px] italic text-ink-faint ${canceled ? 'line-through' : ''}`}
                    title={c.message_preview}
                  >
                    “{c.message_preview}”
                  </div>
                ) : null}
                {canceled && c.canceled_by_incident ? (
                  <div className="truncate text-[11px] text-positive-700">
                    Canceled by <Mono title={c.canceled_by_incident}>{truncateMiddle(c.canceled_by_incident, 16)}</Mono>
                  </div>
                ) : null}
              </td>
              <td className={`${TD} text-ink-muted`}>
                <div className={canceled ? 'line-through' : ''}>{fmtDateTime(c.scheduled_for)}</div>
                {canceled ? <div className={SUB}>Was scheduled</div> : null}
              </td>
              <td className={`${TD} text-right tabular-nums ${canceled ? 'text-ink-faint line-through' : 'text-ink'}`}>
                {money(c.amount_cents)}
              </td>
              <td className={`${TD} text-right`}>
                <Chip tone={canceled ? 'gray' : c.status === 'PENDING' ? 'amber' : 'blue'}>{humanize(c.status)}</Chip>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** Honesty label: collection actions are synthetic and never sent to a customer. */
function SyntheticNote() {
  return (
    <span className="rounded bg-neutral-50 px-1.5 py-px text-[11px] font-medium text-neutral-700 ring-1 ring-inset ring-line">
      Synthetic, never sent
    </span>
  );
}

function ForecastSection({ ledger }: { ledger: Ledger }) {
  const fc = ledger.forecast;
  const prev = ledger.forecast_history?.[0] ?? null;
  if (!fc) return <Empty>No cash forecast generated yet.</Empty>;
  const delta = prev ? fc.weighted_expected_cents - prev.weighted_expected_cents : 0;
  return (
    <div className="space-y-3">
      <dl className="grid grid-cols-2 gap-4 px-2">
        <div>
          <dt className="text-xs text-ink-faint">Weighted expected</dt>
          <dd className="mt-0.5 flex items-baseline gap-1.5 tabular-nums">
            {prev ? (
              <>
                <span className="text-xs text-ink-faint line-through">{money(prev.weighted_expected_cents)}</span>
                <ArrowRight className="h-3 w-3 self-center text-ink-dim" aria-label="now" />
              </>
            ) : null}
            <span className="text-base font-semibold text-ink">{money(fc.weighted_expected_cents)}</span>
          </dd>
          {prev ? (
            <dd
              className={`text-[11px] tabular-nums ${delta > 0 ? 'text-positive-700' : delta < 0 ? 'text-negative-600' : 'text-ink-faint'}`}
            >
              {moneyDelta(delta)} vs v{prev.version}
            </dd>
          ) : (
            <dd className={SUB}>No prior version</dd>
          )}
        </div>
        <div>
          <dt className="text-xs text-ink-faint">Total expected</dt>
          <dd className="mt-0.5 text-base font-semibold tabular-nums text-ink">{money(fc.total_expected_cents)}</dd>
          <dd className={`flex gap-3 ${SUB}`} title={fc.forecast_id}>
            <span className="tabular-nums">v{fc.version}</span>
            <span className="truncate">{fc.generated_by}</span>
          </dd>
        </div>
      </dl>
      {fc.buckets?.length ? <ForecastChart buckets={fc.buckets} /> : null}
      {fc.lines?.length ? (
        <table className={TABLE}>
          <thead>
            <tr className={THEAD_ROW}>
              <th className={TH}>Invoice</th>
              <th className={TH}>Expected</th>
              <th className={`${TH} text-right`}>Confidence</th>
              <th className={`${TH} text-right`}>Weighted</th>
            </tr>
          </thead>
          <tbody>
            {fc.lines.map((l) => (
              <tr
                key={`${l.invoice_id}-${l.expected_date}`}
                className={ROW}
                title={`Basis: ${humanize(l.basis)}, amount ${money(l.amount_cents)}`}
              >
                <td className={`${TD} truncate`}>
                  <Mono className="text-ink-muted" title={l.invoice_id}>{truncateMiddle(l.invoice_id, 20)}</Mono>
                </td>
                <td className={`${TD} text-ink-muted`}>
                  {fmtDate(l.expected_date, true)}
                  <div className={`text-[11px] ${l.basis === 'OVERDUE_RISK' ? 'text-warning-700' : 'text-ink-faint'}`}>
                    {l.basis === 'OVERDUE_RISK' ? 'Overdue risk' : 'Due date'}
                  </div>
                </td>
                <td className={`${TD} text-right tabular-nums text-ink-muted`}>{fmtPercentBps(l.confidence_bps)}</td>
                <td className={`${TD} text-right tabular-nums text-ink`}>{money(l.weighted_cents)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {ledger.forecast_history?.length ? (
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 px-2 text-[11px] text-ink-faint">
          <span>History</span>
          {ledger.forecast_history.map((h) => (
            <span key={h.forecast_id} className="tabular-nums" title={h.forecast_id}>
              v{h.version} <span className="text-ink-muted">{money(h.weighted_expected_cents)}</span>
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function JournalEntries({ ledger }: { ledger: Ledger }) {
  const entries = ledger.journal_entries ?? [];
  if (!entries.length) return null;
  return (
    <details className="group mt-5 border-t border-line pt-2">
      <summary className="flex cursor-pointer list-none items-center justify-between rounded px-2 py-1 text-[13px] font-medium text-ink-muted hover:text-ink">
        <span>
          Journal entries <span className="tabular-nums text-ink-faint">{entries.length}</span>
        </span>
        <span className="text-ink-dim transition-transform group-open:rotate-90" aria-hidden>
          ›
        </span>
      </summary>
      <table className={`${TABLE} mt-1`}>
        <colgroup>
          <col className="w-[34%]" />
          <col />
          <col />
        </colgroup>
        <thead>
          <tr className={THEAD_ROW}>
            <th className={TH}>Entry</th>
            <th className={TH}>Debit</th>
            <th className={TH}>Credit</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((je) => (
            <tr key={je.journal_entry_id} className={ROW}>
              <td className={`${TD} min-w-0`}>
                <Mono className="block truncate text-ink-muted" title={je.journal_entry_id}>
                  {truncateMiddle(je.journal_entry_id, 18)}
                </Mono>
                <div className="mt-0.5">
                  <Chip tone={je.entry_type === 'APPLICATION_REVERSAL' ? 'amber' : je.entry_type === 'REFUND' ? 'red' : 'slate'}>
                    {humanize(je.entry_type)}
                  </Chip>
                </div>
                {je.compensates_entry_id ? (
                  <div className={`truncate ${SUB}`}>
                    Compensates <Mono title={je.compensates_entry_id}>{truncateMiddle(je.compensates_entry_id, 14)}</Mono>
                  </div>
                ) : null}
              </td>
              <td className={`${TD} min-w-0`}>
                {je.debit_lines.map((l, i) => (
                  <div key={i} className="flex justify-between gap-2" title={l.account}>
                    <span className="truncate text-ink-muted">{l.account}</span>
                    <span className="shrink-0 tabular-nums text-ink">{money(l.amount_cents)}</span>
                  </div>
                ))}
              </td>
              <td className={`${TD} min-w-0`}>
                {je.credit_lines.map((l, i) => (
                  <div key={i} className="flex justify-between gap-2" title={l.account}>
                    <span className="truncate text-ink-muted">{l.account}</span>
                    <span className="shrink-0 tabular-nums text-ink">{money(l.amount_cents)}</span>
                  </div>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

export function FinancialState({
  ledger,
  loading,
  error,
  statusMap,
  resetKey,
  className = '',
}: {
  ledger: Ledger | undefined;
  loading: boolean;
  error: Error | null;
  statusMap: StatusMap;
  resetKey: string;
  className?: string;
}) {
  const pendingCollections = useMemo(
    () => (ledger?.collection_actions ?? []).filter((c) => c.status === 'PENDING').length,
    [ledger],
  );
  return (
    <Panel
      title="Financial state"
      icon={<Landmark className="h-4 w-4" />}
      className={className}
      bodyClassName="overflow-y-auto px-4 py-3"
      right={
        ledger ? (
          <span className="flex items-baseline gap-3 text-xs tabular-nums text-ink-faint">
            <span>State v{ledger.state_version}</span>
            <span>As of {fmtDate(ledger.as_of, true)}</span>
          </span>
        ) : loading ? (
          <Spinner />
        ) : null
      }
    >
      {!ledger ? (
        error ? (
          <InlineError error={error} />
        ) : (
          <EmptyState title="Loading ledger…" compact />
        )
      ) : (
        <>
          <SectionLabel right={`${(ledger.invoices ?? []).length}`}>Invoices</SectionLabel>
          <InvoicesTable invoices={ledger.invoices ?? []} statusMap={statusMap} resetKey={resetKey} />

          <SectionLabel right={`${(ledger.payments ?? []).length}`}>Payments</SectionLabel>
          <PaymentsList payments={ledger.payments ?? []} statusMap={statusMap} resetKey={resetKey} />

          <SectionLabel right={`${(ledger.allocations ?? []).length}`}>Allocations</SectionLabel>
          <AllocationsList allocations={ledger.allocations ?? []} statusMap={statusMap} resetKey={resetKey} />

          <SectionLabel
            right={
              <span className="flex items-center gap-2">
                {pendingCollections ? <span className="font-medium text-warning-700">{pendingCollections} pending</span> : null}
                <SyntheticNote />
              </span>
            }
          >
            Collection actions
          </SectionLabel>
          <CollectionsList actions={ledger.collection_actions ?? []} statusMap={statusMap} resetKey={resetKey} />

          <SectionLabel>Cash forecast</SectionLabel>
          <ForecastSection ledger={ledger} />

          <JournalEntries ledger={ledger} />
          {error ? <InlineError error={error} className="mt-3" /> : null}
        </>
      )}
    </Panel>
  );
}
