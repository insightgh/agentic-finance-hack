import type { ReactNode } from 'react';
import type { ExecutionResult, Incident } from '../../types/api';
import { fmtDateTime, fmtDuration, shortHash } from '../../lib/format';
import { Chip } from '../ui/Chip';
import { Mono } from '../ui/Misc';
import { SubCard } from '../ui/Panel';

function IdList({ ids, tone }: { ids: string[] | null | undefined; tone?: string }) {
  if (!ids?.length) return <span className="text-ink-dim">None</span>;
  return (
    <span className="flex flex-wrap justify-end gap-x-2 gap-y-0.5">
      {ids.map((id) => (
        <Mono key={id} className={tone ?? 'text-ink-muted'}>
          {id}
        </Mono>
      ))}
    </span>
  );
}

function Row({ k, children }: { k: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3 py-1">
      <dt className="shrink-0 text-ink-faint">{k}</dt>
      <dd className="min-w-0 text-right">{children}</dd>
    </div>
  );
}

function Metric({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-[11px] text-ink-faint">{label}</div>
      <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-ink">{children}</div>
    </div>
  );
}

export function ExecutionPanel({ execution, incident }: { execution: ExecutionResult | null; incident: Incident }) {
  if (!execution) {
    const waiting = incident.status === 'AWAITING_APPROVAL';
    return (
      <SubCard title="Execution result">
        <div className="text-xs text-ink-faint">
          {waiting
            ? 'Nothing has been committed. The ledger is untouched until the approver decides.'
            : 'The selected plan is committed atomically in a MongoDB multi-document transaction once policy allows.'}
        </div>
      </SubCard>
    );
  }
  const e = execution;
  const ok = e.status === 'COMMITTED' || e.status === 'ALREADY_COMMITTED';
  return (
    <SubCard
      title="Execution result"
      tone={ok ? undefined : 'border-negative-100'}
      right={
        <Chip tone={e.status === 'COMMITTED' ? 'green' : e.status === 'ALREADY_COMMITTED' ? 'blue' : 'red'} size="sm">
          {e.status}
        </Chip>
      }
    >
      <div className="grid grid-cols-3 gap-4">
        <Metric label="State version">
          v{e.state_version_before} <span className="font-normal text-ink-dim">→</span> v{e.state_version_after}
        </Metric>
        <Metric label="Commit time">{fmtDuration(e.duration_ms)}</Metric>
        <Metric label="Sandbox hash">
          {e.sandbox_hash_match ? (
            <span className="text-positive-700">Matches</span>
          ) : e.sandbox_hash_match === false ? (
            <span className="text-negative-600">Mismatch</span>
          ) : (
            <span className="font-normal text-ink-dim">n/a</span>
          )}
        </Metric>
      </div>
      <dl className="mt-3 divide-y divide-line border-t border-line text-[11.5px]">
        <Row k="Transaction">
          <Mono className="text-ink-muted">{e.transaction}</Mono>
        </Row>
        <Row k="Journal entries added">
          <IdList ids={e.journal_entries_added} tone="text-ink" />
        </Row>
        <Row k="Allocations added">
          <IdList ids={e.allocations_added} tone="text-ink" />
        </Row>
        {e.allocations_reversed ? (
          <Row k="Allocations reversed">
            <IdList ids={e.allocations_reversed} tone="text-ink-faint line-through" />
          </Row>
        ) : null}
        <Row k="Collection actions canceled">
          <IdList ids={e.collection_actions_canceled} tone="text-ink" />
        </Row>
        <Row k="Forecast">
          <Mono className="text-ink-muted">{e.forecast_id ?? '—'}</Mono>
        </Row>
        <Row k="Result state hash">
          <Mono className="text-ink-muted" title={e.result_state_hash ?? undefined}>
            {shortHash(e.result_state_hash, 16)}
          </Mono>
        </Row>
        <Row k="Committed at">
          <span className="tabular-nums text-ink-muted">{fmtDateTime(e.committed_at)}</span>
        </Row>
      </dl>
    </SubCard>
  );
}
