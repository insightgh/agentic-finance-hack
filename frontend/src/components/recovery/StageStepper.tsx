import { Check, X } from 'lucide-react';
import type { Incident } from '../../types/api';
import { fmtTime, humanize } from '../../lib/format';
import { FAILURE_INCIDENT_STATUSES } from '../../lib/status';

interface Step {
  key: string;
  label: string;
  statuses: string[];
}

const STEPS: Step[] = [
  { key: 'DETECTED', label: 'Detected', statuses: ['DETECTED'] },
  { key: 'INVESTIGATING', label: 'Investigating', statuses: ['INVESTIGATING'] },
  { key: 'IMPACT_TRACED', label: 'Impact traced', statuses: ['IMPACT_TRACED'] },
  { key: 'PLANNING', label: 'Planning', statuses: ['PLANNING'] },
  { key: 'SIMULATING', label: 'Simulating', statuses: ['SIMULATING'] },
  { key: 'VALIDATING', label: 'Validating', statuses: ['VALIDATING'] },
  { key: 'DECIDE', label: 'Executing', statuses: ['EXECUTING', 'AWAITING_APPROVAL'] },
  { key: 'MEMORY_UPDATING', label: 'Memory updating', statuses: ['MEMORY_UPDATING', 'MEMORY_SYNC_PENDING'] },
  { key: 'RECOVERED', label: 'Recovered', statuses: ['RECOVERED'] },
];

function stepIndex(status: string): number {
  return STEPS.findIndex((s) => s.statuses.includes(status));
}

type StepState = 'done' | 'current' | 'waiting' | 'failed' | 'todo' | 'complete';

export function StageStepper({ incident }: { incident: Incident }) {
  const history = incident.stage_history ?? [];
  const status = incident.status;
  const failed = FAILURE_INCIDENT_STATUSES.has(status);

  let maxReached = -1;
  for (const h of history) maxReached = Math.max(maxReached, stepIndex(h.status));
  const curIdx = failed ? Math.max(0, maxReached) : stepIndex(status);
  const effective = curIdx === -1 ? maxReached : curIdx;

  const reachedStatuses = new Set(history.map((h) => h.status));
  reachedStatuses.add(status);

  const firstAt = (i: number): string | null => {
    const h = history.find((x) => STEPS[i].statuses.includes(x.status));
    return h?.at ?? null;
  };

  return (
    <ol className="flex w-full items-start" aria-label="Incident stage">
      {STEPS.map((step, i) => {
        let state: StepState;
        if (status === 'RECOVERED') state = i === STEPS.length - 1 ? 'complete' : 'done';
        else if (failed && i === effective) state = 'failed';
        else if (i < effective) state = 'done';
        else if (i === effective) state = status === 'AWAITING_APPROVAL' || status === 'MEMORY_SYNC_PENDING' ? 'waiting' : 'current';
        else state = 'todo';

        let label = step.label;
        if (step.key === 'DECIDE') {
          const awaited = reachedStatuses.has('AWAITING_APPROVAL');
          const executed = reachedStatuses.has('EXECUTING');
          if (status === 'AWAITING_APPROVAL') label = 'Awaiting approval';
          else if (awaited && executed) label = 'Approved, executing';
          else if (awaited && !executed) label = 'Awaiting approval';
          else label = 'Executing';
        }
        if (step.key === 'MEMORY_UPDATING' && status === 'MEMORY_SYNC_PENDING') label = 'Memory sync pending';
        if (state === 'failed') label = humanize(status);

        const dot =
          state === 'done' || state === 'complete'
            ? 'bg-positive-100 text-positive-700'
            : state === 'current'
              ? 'bg-brand-50 text-brand-700 ring-2 ring-inset ring-brand-600'
              : state === 'waiting'
                ? 'bg-warning-50 text-warning-700 ring-1 ring-inset ring-warning-500'
                : state === 'failed'
                  ? 'bg-negative-50 text-negative-700 ring-1 ring-inset ring-negative-500'
                  : 'bg-panel text-ink-dim ring-1 ring-inset ring-linestrong';
        const text =
          state === 'done' || state === 'complete'
            ? 'text-ink-muted'
            : state === 'current'
              ? 'font-semibold text-brand-700'
              : state === 'waiting'
                ? 'font-semibold text-warning-700'
                : state === 'failed'
                  ? 'font-semibold text-negative-700'
                  : 'text-ink-dim';
        const connector = i < effective || status === 'RECOVERED' ? 'bg-positive-500' : 'bg-line';
        const at = firstAt(i);
        return (
          <li
            key={step.key}
            className="relative flex min-w-0 flex-1 flex-col items-center text-center"
            aria-current={state === 'current' || state === 'waiting' ? 'step' : undefined}
          >
            {i > 0 ? <span className={`absolute right-1/2 top-[9px] h-px w-full ${connector}`} aria-hidden /> : null}
            <span className={`relative z-10 flex h-[18px] w-[18px] items-center justify-center rounded-full text-[10px] font-semibold tabular-nums ${dot}`}>
              {state === 'done' || state === 'complete' ? (
                <Check className="h-3 w-3" strokeWidth={3} />
              ) : state === 'failed' ? (
                <X className="h-3 w-3" strokeWidth={3} />
              ) : (
                i + 1
              )}
            </span>
            <span className={`mt-1 max-w-full truncate px-1 text-[11.5px] ${text}`} title={at ? `${label}, ${fmtTime(at)}` : label}>
              {label}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
