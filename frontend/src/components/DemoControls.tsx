import { Check, RotateCcw } from 'lucide-react';
import type { Incident } from '../types/api';
import { humanize } from '../lib/format';
import { incidentTone } from '../lib/status';
import { Chip } from './ui/Chip';
import { Mono, Spinner } from './ui/Misc';

export type DemoAction = 'reset' | 'create' | 'evidence' | 'learning';

interface StepButtonProps {
  n: number;
  label: string;
  onClick: () => void;
  loading: boolean;
  disabled: boolean;
  done: boolean;
  next: boolean;
  endpoint: string;
}

function StepButton({ n, label, onClick, loading, disabled, done, next, endpoint }: StepButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled || loading}
      title={endpoint}
      aria-busy={loading || undefined}
      aria-label={`Step ${n}: ${label}${done ? ' (done)' : ''}`}
      className={`inline-flex h-9 shrink-0 items-center gap-2 whitespace-nowrap rounded-md px-3 text-[13px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
        next ? 'bg-brand-600 text-white hover:bg-brand-700' : 'bg-panel text-ink ring-1 ring-line hover:bg-raised'
      }`}
    >
      <span
        aria-hidden
        className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold tabular-nums ${
          next ? 'bg-brand-700 text-white' : done ? 'bg-positive-50 text-positive-700' : 'bg-sunken text-ink-muted'
        }`}
      >
        {loading ? <Spinner className="h-3 w-3" /> : done ? <Check className="h-3 w-3" /> : n}
      </span>
      {label}
    </button>
  );
}

export function DemoControls({
  pending,
  onCreate,
  onSubmitEvidence,
  onLearningTest,
  onReset,
  resetting,
  step1Done,
  step2Done,
  step3Done,
  latestIncident,
  fastPolling,
  disabled,
}: {
  pending: DemoAction | null;
  onCreate: () => void;
  onSubmitEvidence: () => void;
  onLearningTest: () => void;
  onReset: () => void;
  resetting: boolean;
  step1Done: boolean;
  step2Done: boolean;
  step3Done: boolean;
  latestIncident: Incident | null;
  fastPolling: boolean;
  disabled: boolean;
}) {
  const nextStep = !step1Done ? 1 : !step2Done ? 2 : !step3Done ? 3 : 0;
  return (
    <div className="flex items-center gap-3 rounded-lg bg-panel px-4 py-3 shadow-panel ring-1 ring-line">
      <ol className="flex min-w-0 items-center gap-2" aria-label="Demo steps">
        <li>
          <StepButton
            n={1}
            label="Create incident"
            onClick={onCreate}
            loading={pending === 'create'}
            disabled={disabled || (pending !== null && pending !== 'create')}
            done={step1Done}
            next={nextStep === 1}
            endpoint="POST /api/demo/create-incident — the accounting agent misallocates PAY-9001"
          />
        </li>
        <li aria-hidden className="h-px w-4 bg-linestrong" />
        <li>
          <StepButton
            n={2}
            label="Submit corrected remittance"
            onClick={onSubmitEvidence}
            loading={pending === 'evidence'}
            disabled={disabled || (pending !== null && pending !== 'evidence')}
            done={step2Done}
            next={nextStep === 2}
            endpoint="POST /api/demo/submit-evidence — verified bank evidence; Rewind recovers"
          />
        </li>
        <li aria-hidden className="h-px w-4 bg-linestrong" />
        <li>
          <StepButton
            n={3}
            label="Run learning test"
            onClick={onLearningTest}
            loading={pending === 'learning'}
            disabled={disabled || (pending !== null && pending !== 'learning')}
            done={step3Done}
            next={nextStep === 3}
            endpoint="POST /api/demo/run-learning-test — new payment, baseline vs Rewind"
          />
        </li>
      </ol>

      <button
        type="button"
        onClick={onReset}
        disabled={resetting || (pending !== null && pending !== 'reset') || disabled}
        aria-busy={resetting || undefined}
        title="POST /api/demo/reset for this tenant"
        className="inline-flex h-9 items-center gap-1.5 rounded-md px-2 text-[13px] font-medium text-ink-muted transition-colors hover:bg-raised hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
      >
        {resetting ? <Spinner className="h-3.5 w-3.5" /> : <RotateCcw className="h-3.5 w-3.5" />}
        Reset
      </button>

      <div className="ml-auto flex min-w-0 items-center gap-3 text-xs">
        <span className="text-ink-faint">Latest incident</span>
        {latestIncident ? (
          <>
            <Mono className="truncate text-ink" title={latestIncident.incident_id}>
              {latestIncident.incident_id}
            </Mono>
            <Chip tone={incidentTone(latestIncident.status)}>{humanize(latestIncident.status)}</Chip>
          </>
        ) : (
          <span className="text-ink-muted">None</span>
        )}
        <span className="flex items-center gap-1.5 text-ink-faint" title="Polling cadence">
          <span className={`h-1.5 w-1.5 rounded-full ${fastPolling ? 'bg-info-500' : 'bg-neutral-500'}`} />
          <span className="tabular-nums">{fastPolling ? '1s' : '4s'}</span>
        </span>
      </div>
    </div>
  );
}
