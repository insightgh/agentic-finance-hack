import { ArrowRight, ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';
import type { BlastRadius, Evidence, Incident, Investigation } from '../../types/api';
import { fmtDateTime, fmtDuration, humanize, money, msBetween, shortHash } from '../../lib/format';
import { incidentTone, memoryStatusTone, modeTone } from '../../lib/status';
import { Chip } from '../ui/Chip';
import { Mono } from '../ui/Misc';
import { StageStepper } from './StageStepper';

function Field({ label, children, className = '' }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className={`min-w-0 ${className}`}>
      <div className="text-[11.5px] text-ink-faint">{label}</div>
      <div className="mt-0.5 text-[13px] text-ink">{children}</div>
    </div>
  );
}

function BlockTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-2 flex min-h-[20px] items-center justify-between gap-2">
      <h4 className="text-[13px] font-semibold text-ink">{children}</h4>
      {right ? <div className="flex shrink-0 items-center gap-1.5 text-[11.5px] text-ink-faint">{right}</div> : null}
    </div>
  );
}

function policyTone(decision: string): 'green' | 'red' | 'amber' {
  return decision === 'AUTO_EXECUTE' ? 'green' : decision === 'DENY' ? 'red' : 'amber';
}

/** One-line statement of what went wrong, plus the incident state. */
export function IncidentHeader({ incident }: { incident: Incident }) {
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <Mono className="text-[13px] font-semibold text-ink">{incident.incident_id}</Mono>
        <Chip tone={incidentTone(incident.status)} dot size="sm">
          {humanize(incident.status)}
        </Chip>
        <span className="text-[12px] text-ink-faint">{humanize(incident.incident_type)}</span>
      </div>
      <p className="mt-1.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[14px] text-ink">
        <span>Payment</span>
        <Mono className="text-[13px] font-medium text-ink">{incident.payment_id}</Mono>
        <span className="text-ink-muted">was applied to</span>
        <Mono className="text-[13px] text-negative-700 line-through decoration-negative-500/60">{incident.wrong_invoice_id}</Mono>
        <ArrowRight className="h-3.5 w-3.5 text-ink-dim" aria-label="should be" />
        <Mono className="text-[13px] font-medium text-positive-700">{incident.correct_invoice_id}</Mono>
      </p>
    </div>
  );
}

function IncidentMeta({ incident }: { incident: Incident }) {
  const elapsed = msBetween(incident.created_at, incident.resolved_at);
  return (
    <dl className="grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-x-6 gap-y-2 text-[12px]">
      <div>
        <dt className="text-ink-faint">Opened</dt>
        <dd className="tabular-nums text-ink">{fmtDateTime(incident.created_at)}</dd>
      </div>
      {incident.resolved_at ? (
        <div>
          <dt className="text-ink-faint">Resolved</dt>
          <dd className="tabular-nums text-positive-700">{fmtDateTime(incident.resolved_at)}</dd>
        </div>
      ) : null}
      {elapsed !== null ? (
        <div>
          <dt className="text-ink-faint">Time to recover</dt>
          <dd className="tabular-nums text-ink">{fmtDuration(elapsed)}</dd>
        </div>
      ) : null}
      {incident.detected_via ? (
        <div>
          <dt className="text-ink-faint">Detected via</dt>
          <dd>
            <Mono className="text-ink">{incident.detected_via}</Mono>
          </dd>
        </div>
      ) : null}
      <div>
        <dt className="text-ink-faint">Base state</dt>
        <dd className="tabular-nums text-ink">v{incident.base_state_version}</dd>
      </div>
    </dl>
  );
}

function EvidenceItem({ ev }: { ev: Evidence }) {
  const c = ev.content ?? {};
  return (
    <li className="py-2.5 first:pt-0 last:pb-0">
      <div className="flex items-center gap-2">
        <Mono className="text-ink">{ev.evidence_id}</Mono>
        <Chip tone="blue">{humanize(ev.source_type)}</Chip>
        <Chip tone={ev.verified ? 'green' : 'amber'} className="ml-auto">
          {ev.verified ? 'verified' : 'unverified'}
        </Chip>
      </div>
      {ev.verification ? <div className="mt-1 text-[12px] text-ink-muted">{ev.verification}</div> : null}
      <dl className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-0.5 text-[12px]">
        {c.payment_id ? (
          <div className="flex gap-1.5">
            <dt className="text-ink-faint">Payment</dt>
            <dd>
              <Mono className="text-ink">{c.payment_id}</Mono>
            </dd>
          </div>
        ) : null}
        {c.invoice_id ? (
          <div className="flex gap-1.5">
            <dt className="text-ink-faint">Invoice</dt>
            <dd>
              <Mono className="text-positive-700">{c.invoice_id}</Mono>
            </dd>
          </div>
        ) : null}
        {typeof c.amount_cents === 'number' ? (
          <div className="flex gap-1.5">
            <dt className="text-ink-faint">Amount</dt>
            <dd className="tabular-nums text-ink">{money(c.amount_cents)}</dd>
          </div>
        ) : null}
        {c.customer_id ? (
          <div className="flex min-w-0 gap-1.5">
            <dt className="text-ink-faint">Customer</dt>
            <dd className="truncate">
              <Mono className="text-ink-muted">{c.customer_id}</Mono>
            </dd>
          </div>
        ) : null}
      </dl>
      {c.note ? <div className="mt-1 text-[12px] text-ink-muted">“{c.note}”</div> : null}
      <div className="mt-1.5 flex items-center gap-3 text-[11px] text-ink-faint">
        <span className="min-w-0 truncate" title={ev.source_identifier}>
          {ev.source_identifier}
        </span>
        <Mono className="text-[11px]" title={ev.content_hash}>
          {shortHash(ev.content_hash, 12)}
        </Mono>
        <span className="ml-auto shrink-0 tabular-nums">{fmtDateTime(ev.received_at)}</span>
      </div>
    </li>
  );
}

export function DetectionCard({ evidence, investigation }: { evidence: Evidence[]; investigation: Investigation | null }) {
  const c = investigation?.contradiction;
  return (
    <section className="min-w-0">
      <BlockTitle>Detection</BlockTitle>
      {c ? (
        <div className="mb-3 rounded-md bg-sunken px-3 py-2.5">
          <div className="text-[12px] text-ink-faint">
            Field <Mono className="text-ink-muted">{c.field}</Mono>
          </div>
          <div className="mt-1.5 grid grid-cols-[1fr_auto_1fr] items-end gap-2">
            <div className="min-w-0">
              <div className="text-[11.5px] text-ink-faint">Current ledger</div>
              <Mono className="text-[13px] font-semibold text-negative-700 line-through decoration-negative-500/60">{c.current_value}</Mono>
            </div>
            <ArrowRight className="mb-1 h-3.5 w-3.5 text-ink-dim" aria-hidden />
            <div className="min-w-0">
              <div className="text-[11.5px] text-ink-faint">Verified evidence</div>
              <Mono className="text-[13px] font-semibold text-positive-700">{c.verified_value}</Mono>
            </div>
          </div>
        </div>
      ) : (
        <div className="mb-3 text-[12px] text-ink-faint">Contradiction details appear once the investigation completes.</div>
      )}
      {evidence.length ? (
        <ul className="divide-y divide-line">
          {evidence.map((ev) => (
            <EvidenceItem key={ev.evidence_id} ev={ev} />
          ))}
        </ul>
      ) : (
        <div className="text-[12px] text-ink-faint">No evidence attached yet.</div>
      )}
    </section>
  );
}

/** Provider + mode + fallback label. Always rendered where the investigation is summarised. */
function ReasonerLabel({ investigation }: { investigation: Investigation }) {
  const inv = investigation;
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <Mono className="text-ink-muted">{inv.provider}</Mono>
      <Chip tone={modeTone(inv.mode)}>{inv.mode}</Chip>
      {inv.fallback ? (
        <span className="text-[11.5px] font-medium text-warning-700" title={inv.fallback_error ?? undefined}>
          fallback{inv.fallback_error ? `: ${inv.fallback_error}` : ''}
        </span>
      ) : null}
    </span>
  );
}

export function InvestigationCard({ investigation }: { investigation: Investigation | null }) {
  if (!investigation) {
    return (
      <section className="min-w-0">
        <BlockTitle>Investigation</BlockTitle>
        <div className="text-[12px] text-ink-faint">Rewind is investigating…</div>
      </section>
    );
  }
  const inv = investigation;
  const hasConfidence = inv.confidence !== undefined && inv.confidence !== null;
  return (
    <section className="min-w-0">
      <BlockTitle right={<ReasonerLabel investigation={inv} />}>Investigation</BlockTitle>
      <p className="text-[13px] leading-relaxed text-ink">{inv.summary}</p>
      {hasConfidence || inv.model ? (
        <dl className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[12px]">
          {hasConfidence ? (
            <div className="flex gap-1.5">
              <dt className="text-ink-faint">Confidence</dt>
              <dd className="font-medium tabular-nums text-ink">
                {typeof inv.confidence === 'number' ? `${Math.round(inv.confidence * 100)}%` : String(inv.confidence)}
              </dd>
            </div>
          ) : null}
          {inv.model ? (
            <div className="flex gap-1.5">
              <dt className="text-ink-faint">Model</dt>
              <dd>
                <Mono className="text-ink-muted">{inv.model}</Mono>
              </dd>
            </div>
          ) : null}
        </dl>
      ) : null}
      <div className="mt-3 rounded-md bg-warning-50 px-3 py-2">
        <div className="text-[12px] font-semibold text-warning-700">Suspected cause</div>
        <div className="mt-0.5 text-[12.5px] leading-relaxed text-ink">{inv.suspected_cause}</div>
        {inv.suspected_memory_ids?.length ? (
          <div className="mt-1 flex flex-wrap gap-1">
            {inv.suspected_memory_ids.map((m) => (
              <Mono key={m} className="rounded bg-panel px-1 text-[11px] text-ink-muted ring-1 ring-inset ring-line">
                {m}
              </Mono>
            ))}
          </div>
        ) : null}
      </div>
      {inv.retrieved_memories?.length ? (
        <div className="mt-3">
          <div className="mb-1 text-[12px] font-semibold text-ink-muted">Retrieved memories</div>
          <ul className="divide-y divide-line">
            {inv.retrieved_memories.map((m) => (
              <li key={m.memory_id} className="py-1.5 text-[12px]">
                <div className="flex items-center gap-1.5">
                  <Mono className="truncate text-ink-muted" title={m.memory_id}>
                    {m.memory_id}
                  </Mono>
                  <Chip tone={memoryStatusTone(m.status)} className="ml-auto">
                    {m.status}
                  </Chip>
                </div>
                <div className={`mt-0.5 ${m.status === 'SUPERSEDED' ? 'text-ink-faint line-through' : 'text-ink'}`}>{m.content}</div>
                <div className="mt-0.5 flex gap-3 text-[11px] text-ink-faint">
                  <span>{m.provider}</span>
                  {typeof m.score === 'number' ? <span className="tabular-nums">Score {m.score.toFixed(2)}</span> : null}
                </div>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {inv.uncertainties?.length ? (
        <div className="mt-3">
          <div className="mb-1 text-[12px] font-semibold text-ink-muted">Uncertainties</div>
          <ul className="list-disc space-y-0.5 pl-4 text-[12px] text-ink-muted">
            {inv.uncertainties.map((u, i) => (
              <li key={i}>{u}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

const IMPACT_TONE: Record<string, 'red' | 'amber' | 'blue' | 'slate'> = {
  MISALLOCATED_AMOUNT: 'red',
  INCORRECT_STATUS: 'red',
  ACCOUNTING_ENTRY: 'amber',
  PENDING_ACTION: 'amber',
  INCORRECT_FORECAST: 'blue',
};

export function BlastRadiusCard({ blast }: { blast: BlastRadius | null }) {
  if (!blast) {
    return (
      <section className="min-w-0">
        <BlockTitle>Blast radius</BlockTitle>
        <div className="text-[12px] text-ink-faint">Tracing dependencies…</div>
      </section>
    );
  }
  const fi = blast.forecast_impact;
  return (
    <section className="min-w-0">
      <BlockTitle
        right={
          <Mono className="text-ink-faint" title="Traversal method">
            {blast.traversal_method}
          </Mono>
        }
      >
        Blast radius
      </BlockTitle>
      <dl className="grid grid-cols-3 gap-3">
        <div>
          <dt className="text-[11.5px] text-ink-faint">Misallocated</dt>
          <dd className="text-[16px] font-semibold tabular-nums text-negative-700">{money(blast.misallocated_amount_cents)}</dd>
        </div>
        <div>
          <dt className="text-[11.5px] text-ink-faint">Potential exposure</dt>
          <dd className="text-[16px] font-semibold tabular-nums text-warning-700">{money(blast.potential_exposure_cents)}</dd>
        </div>
        <div>
          <dt className="text-[11.5px] text-ink-faint">Realized loss</dt>
          <dd className={`text-[16px] font-semibold tabular-nums ${blast.realized_loss_cents > 0 ? 'text-negative-700' : 'text-positive-700'}`}>
            {money(blast.realized_loss_cents)}
          </dd>
        </div>
      </dl>
      <p className="mt-2.5 text-[12px] leading-relaxed text-ink-muted">
        Counted once by payment <Mono className="text-ink">{blast.dedup_basis}</Mono>. A naive sum would report{' '}
        <span className="tabular-nums text-ink line-through decoration-ink-faint">{money(blast.naive_sum_cents)}</span>.
      </p>
      {fi ? (
        <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]">
          <span className="text-ink-faint">Forecast (weighted)</span>
          <span className="tabular-nums text-negative-700">{money(fi.before_weighted_cents)}</span>
          <ArrowRight className="h-3 w-3 text-ink-dim" aria-hidden />
          <span className="tabular-nums text-positive-700">{money(fi.corrected_weighted_cents)}</span>
          {fi.timing_shift ? (
            <span className="w-full truncate text-ink-faint" title={fi.timing_shift}>
              {fi.timing_shift}
            </span>
          ) : null}
        </div>
      ) : null}
      {blast.affected?.length ? (
        <ul className="mt-3 max-h-[420px] divide-y divide-line overflow-y-auto border-t border-line pr-1">
          {blast.affected.map((a) => (
            <li key={`${a.node_id}-${a.impact_class}`} className="py-1.5">
              <div className="flex items-center gap-2 text-[12px]">
                <Chip tone={IMPACT_TONE[a.impact_class] ?? 'slate'}>{humanize(a.impact_class)}</Chip>
                <span className="min-w-0 flex-1 truncate text-ink" title={a.label}>
                  {a.label}
                </span>
                <span className="shrink-0 tabular-nums text-ink-muted">{money(a.amount_cents)}</span>
              </div>
              {a.path?.length ? (
                <div className="mt-0.5 truncate font-mono text-[10.5px] text-ink-faint" title={a.path.join(' → ')}>
                  {a.path.join(' → ')}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

export function IncidentOverview({
  incident,
  evidence,
  investigation,
  blast,
}: {
  incident: Incident;
  evidence: Evidence[];
  investigation: Investigation | null;
  blast: BlastRadius | null;
}) {
  const affected = blast?.affected?.length ?? 0;
  return (
    <div>
      {/* Summary strip: what happened, how big, and the state. */}
      <div className="flex flex-wrap items-start gap-x-10 gap-y-3">
        <div className="min-w-0 flex-1">
          <IncidentHeader incident={incident} />
        </div>
        <Field label="Amount">
          <span className="text-[18px] font-semibold tabular-nums">{money(incident.misallocated_amount_cents)}</span>
        </Field>
        <Field label="Blast radius">
          {blast ? (
            <span className="flex items-baseline gap-2">
              <span className="text-[18px] font-semibold tabular-nums">{affected}</span>
              <span className="text-[12px] text-ink-muted">
                record{affected === 1 ? '' : 's'}, {money(blast.potential_exposure_cents)} exposure
              </span>
            </span>
          ) : (
            <span className="text-[13px] text-ink-faint">Tracing…</span>
          )}
        </Field>
        {incident.policy_decision ? (
          <Field label="Policy">
            <Chip tone={policyTone(incident.policy_decision)} size="sm">
              {humanize(incident.policy_decision)}
            </Chip>
          </Field>
        ) : null}
      </div>

      <div className="mt-4 border-t border-line pt-3">
        <StageStepper incident={incident} />
      </div>

      <details className="group mt-3 border-t border-line pt-2">
        <summary className="flex cursor-pointer list-none items-center gap-2 rounded-md py-1 text-[13px] font-medium text-ink-muted hover:text-ink">
          <ChevronRight className="h-4 w-4 text-ink-faint transition-transform group-open:rotate-90" aria-hidden />
          <span>Evidence, investigation and blast radius</span>
          {investigation ? (
            <span className="ml-auto font-normal">
              <ReasonerLabel investigation={investigation} />
            </span>
          ) : null}
        </summary>
        <div className="mt-3 space-y-4">
          <IncidentMeta incident={incident} />
          <div className="grid grid-cols-3 divide-x divide-line">
            <div className="pr-5">
              <DetectionCard evidence={evidence} investigation={investigation} />
            </div>
            <div className="px-5">
              <InvestigationCard investigation={investigation} />
            </div>
            <div className="pl-5">
              <BlastRadiusCard blast={blast} />
            </div>
          </div>
        </div>
      </details>
    </div>
  );
}
