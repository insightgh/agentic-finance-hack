import type { ReactNode } from 'react';
import type { LedgerSummary, Metrics } from '../types/api';
import { money } from '../lib/format';
import { useFlash } from '../hooks/useFlash';

function Kpi({
  label,
  value,
  display,
  sub,
  negative,
  title,
}: {
  label: string;
  value: number | undefined;
  display: string;
  sub?: ReactNode;
  negative?: boolean;
  title?: string;
}) {
  const flash = useFlash(value);
  return (
    <div className={`min-w-0 px-4 py-3 transition-colors duration-700 ${flash ? 'bg-info-50' : ''}`} title={title}>
      <div className="truncate text-xs text-ink-muted">{label}</div>
      <div
        className={`mt-1 truncate text-xl font-semibold leading-tight tabular-nums ${negative ? 'text-negative-700' : 'text-ink'}`}
      >
        {display}
      </div>
      <div className="mt-0.5 min-h-[16px] truncate text-[11px] text-ink-faint">{sub}</div>
    </div>
  );
}

export function MetricsRow({ summary, metrics }: { summary: LedgerSummary | undefined; metrics: Metrics | undefined }) {
  const b = metrics?.behavior;
  const f = metrics?.financial;
  const misallocated = summary?.misallocated_cents ?? f?.misallocated_cents;
  const corrected = f?.amount_corrected_cents ?? 0;
  const incidents = summary?.incidents_total ?? b?.incidents_total;
  const human = summary?.human_interventions ?? b?.human_interventions;
  const lessons = summary?.lessons_learned ?? b?.lessons_learned;
  const cash = summary?.cash_received_cents ?? f?.cash_received_cents;
  const ar = summary?.outstanding_receivables_cents ?? f?.outstanding_receivables_cents;

  return (
    <div className="grid grid-cols-6 divide-x divide-line overflow-hidden rounded-lg bg-panel shadow-panel ring-1 ring-line">
      <Kpi
        label="Cash received"
        value={cash}
        display={money(cash)}
        sub={summary ? <span className="tabular-nums">{money(summary.unapplied_cash_cents)} unapplied</span> : null}
      />
      <Kpi
        label="Outstanding receivables"
        value={ar}
        display={money(ar)}
        sub={summary ? <span className="tabular-nums">{summary.journal_entry_count} journal entries</span> : null}
      />
      <Kpi
        label="Misallocated"
        value={misallocated}
        display={money(misallocated)}
        negative={!!misallocated && misallocated > 0}
        sub={
          corrected > 0 ? (
            <span className="text-positive-700">
              <span className="tabular-nums">{money(corrected)}</span> corrected
            </span>
          ) : misallocated && misallocated > 0 ? (
            'Applied to the wrong invoice'
          ) : null
        }
      />
      <Kpi
        label="Incidents"
        value={incidents}
        display={incidents === undefined ? '—' : String(incidents)}
        title={b ? `${b.incidents_recovered} recovered, ${b.autonomous_recoveries} autonomous` : undefined}
        sub={
          summary || b ? (
            <span className="tabular-nums">
              {summary ? (
                <span className={summary.incidents_open > 0 ? 'text-warning-700' : ''}>{summary.incidents_open} open</span>
              ) : null}
              {b ? `${summary ? ', ' : ''}${b.incidents_recovered} recovered` : null}
            </span>
          ) : null
        }
      />
      <Kpi
        label="Human interventions"
        value={human}
        display={human === undefined ? '—' : String(human)}
        title={b ? `${b.plans_simulated} plans simulated, ${b.plans_rejected_by_invariants} rejected by invariants` : undefined}
        sub={b ? <span className="tabular-nums">{b.plans_simulated} plans simulated</span> : null}
      />
      <Kpi
        label="Lessons learned"
        value={lessons}
        display={lessons === undefined ? '—' : String(lessons)}
        sub={
          b && b.learning_tests > 0 ? (
            <span className="tabular-nums">
              {b.learning_tests} learning test{b.learning_tests === 1 ? '' : 's'}
            </span>
          ) : null
        }
      />
    </div>
  );
}
