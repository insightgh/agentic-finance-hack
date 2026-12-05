import { CircleHelp } from 'lucide-react';
import type { LearningCase, LearningDecision, LearningTestResult, RewindLearningDecision } from '../../types/api';
import { fmtDate, fmtDateTime, humanize, money } from '../../lib/format';
import { memoryStatusTone, modeTone } from '../../lib/status';
import { Chip } from '../ui/Chip';
import { EmptyState, StepRef } from '../ui/EmptyState';
import { Btn, Mono } from '../ui/Misc';
import { Panel } from '../ui/Panel';

function ResultBadge({ ok }: { ok: boolean }) {
  return <Chip tone={ok ? 'green' : 'red'}>{ok ? 'Correct' : 'Incorrect'}</Chip>;
}

function DecisionRow({
  who,
  d,
  rewind,
  expected,
}: {
  who: string;
  d: LearningDecision | RewindLearningDecision;
  rewind?: RewindLearningDecision;
  expected: string | null;
}) {
  return (
    <tr className="align-top">
      <td className="py-2 pr-3 font-medium text-ink">{who}</td>
      <td className="py-2 pr-3">
        <div className="text-ink">
          {humanize(d.decision)}
          {d.invoice_id ? <Mono className="ml-1.5 text-ink">{d.invoice_id}</Mono> : null}
        </div>
        {!d.correct && expected ? (
          <div className="text-[11px] text-ink-faint">
            Expected <Mono>{expected}</Mono>
          </div>
        ) : null}
        {d.rationale ? <p className="mt-0.5 text-[11.5px] leading-snug text-ink-muted">{d.rationale}</p> : null}
      </td>
      <td className="py-2 pr-3 text-[11px] text-ink-faint">
        <div>
          Memory used{' '}
          {d.memory_ids_used?.length ? <Mono className="text-ink-muted">{d.memory_ids_used.join(', ')}</Mono> : 'none'}
        </div>
        {rewind ? (
          <>
            {rewind.ignored_memory_ids?.length ? (
              <div>
                Ignored <Mono className="text-ink-faint line-through">{rewind.ignored_memory_ids.join(', ')}</Mono>
              </div>
            ) : null}
            <div>
              Evidence used{' '}
              {rewind.evidence_ids_used?.length ? <Mono className="text-ink-muted">{rewind.evidence_ids_used.join(', ')}</Mono> : 'none'}
            </div>
            <div>
              Clarification requested{' '}
              <span className={rewind.requested_clarification ? 'text-warning-700' : 'text-ink-muted'}>
                {rewind.requested_clarification ? 'yes' : 'no'}
              </span>
              <span className="ml-3">
                Committed <span className="text-ink-muted">{rewind.committed ? 'yes' : 'no'}</span>
              </span>
            </div>
          </>
        ) : null}
      </td>
      <td className="py-2 text-right">
        <ResultBadge ok={d.correct} />
      </td>
    </tr>
  );
}

function CaseBlock({ c }: { c: LearningCase }) {
  const ignored = new Set(c.rewind?.ignored_memory_ids ?? []);
  return (
    <div className="border-t border-line pt-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <Mono className="text-[12px] font-semibold text-ink">{c.payment?.payment_id ?? c.case_id}</Mono>
        <span className="text-[13px] font-semibold tabular-nums text-ink">{money(c.payment?.amount_cents)}</span>
        <span className="text-xs text-ink-muted">{c.description}</span>
        {c.payment?.original_memo ? (
          <span className="ml-auto max-w-[45%] truncate text-[11px] italic text-ink-faint" title={c.payment.original_memo}>
            Memo: “{c.payment.original_memo}”
          </span>
        ) : null}
      </div>
      <table className="mt-1 w-full table-fixed text-[12px]">
        <colgroup>
          <col className="w-[110px]" />
          <col />
          <col className="w-[34%]" />
          <col className="w-[90px]" />
        </colgroup>
        <thead>
          <tr className="border-b border-line text-left text-[11px] text-ink-faint">
            <th className="py-1 pr-3 font-normal">Agent</th>
            <th className="py-1 pr-3 font-normal">Decision</th>
            <th className="py-1 pr-3 font-normal">Inputs</th>
            <th className="py-1 text-right font-normal">Result</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          <DecisionRow who="Baseline" d={c.baseline} expected={c.expected_invoice_id} />
          <DecisionRow who="Rewind" d={c.rewind} rewind={c.rewind} expected={c.expected_invoice_id} />
        </tbody>
      </table>
      <details className="group mt-1">
        <summary className="cursor-pointer list-none text-[11.5px] text-ink-muted hover:text-ink">
          Candidate invoices and retrieved memories <span className="inline-block group-open:rotate-90">›</span>
        </summary>
        <div className="mt-2 grid grid-cols-2 gap-5 text-[11px]">
          <div className="min-w-0">
            <div className="mb-1 text-ink-faint">Candidate invoices</div>
            <ul className="divide-y divide-line">
              {(c.candidate_invoices ?? []).map((inv) => {
                const isExpected = inv.invoice_id === c.expected_invoice_id;
                return (
                  <li key={inv.invoice_id} className="flex items-center gap-2 py-1">
                    <Mono className={isExpected ? 'font-semibold text-positive-700' : 'text-ink-muted'}>{inv.invoice_id}</Mono>
                    <span className="tabular-nums text-ink-muted">{money(inv.amount_cents)}</span>
                    <span className="ml-auto text-ink-faint">Due {fmtDate(inv.due_date, true)}</span>
                  </li>
                );
              })}
            </ul>
            <div className="mt-1 text-ink-faint">
              Ground truth: {c.expected_invoice_id ? <Mono className="text-positive-700">{c.expected_invoice_id}</Mono> : 'hold unapplied'}
            </div>
          </div>
          <div className="min-w-0">
            <div className="mb-1 text-ink-faint">Retrieved memories</div>
            {c.retrieved_memories?.length ? (
              <ul className="divide-y divide-line">
                {c.retrieved_memories.map((m) => {
                  const isIgnored = ignored.has(m.memory_id) || m.status === 'SUPERSEDED';
                  return (
                    <li key={m.memory_id} className="py-1">
                      <div className="flex items-center gap-1.5">
                        <Chip tone={memoryStatusTone(m.status)}>{m.status}</Chip>
                        {isIgnored ? <span className="text-ink-faint">Ignored</span> : null}
                        <span className="ml-auto text-ink-dim">
                          {m.provider}
                          {typeof m.score === 'number' ? <span className="ml-2 tabular-nums">{m.score.toFixed(2)}</span> : null}
                        </span>
                      </div>
                      <div className={`mt-0.5 line-clamp-2 ${isIgnored ? 'text-ink-faint line-through' : 'text-ink-muted'}`} title={m.content}>
                        {m.content}
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <div className="text-ink-faint">No memories retrieved.</div>
            )}
          </div>
        </div>
      </details>
    </div>
  );
}

export function LearningTest({
  result,
  onRun,
  running,
  hasLesson,
}: {
  result: LearningTestResult | null;
  onRun: () => void;
  running: boolean;
  hasLesson: boolean;
}) {
  const s = result?.summary;
  const total = s?.cases ?? result?.cases.length ?? 0;
  const fallback = result ? /fallback/i.test(result.reasoning_provider) : false;
  return (
    <Panel
      title="Learning test"
      bodyClassName="p-4"
      right={
        <Btn variant="secondary" onClick={onRun} loading={running} title="POST /api/demo/run-learning-test">
          {result ? 'Run again' : 'Run learning test'}
        </Btn>
      }
    >
      {!result ? (
        <EmptyState icon={<CircleHelp className="h-5 w-5" />} title={running ? 'Running learning test…' : 'No learning test run yet'}>
          {running ? (
            'A fresh agent session is retrieving memory and deciding on new payments. With live providers this can take several seconds.'
          ) : hasLesson ? (
            <>
              Press <StepRef n={3}>Run new incident with learned memory</StepRef> to compare a baseline agent against Rewind on new payments.
            </>
          ) : (
            <>
              First complete <StepRef n={2}>Submit corrected remittance</StepRef> so a lesson exists, then press{' '}
              <StepRef n={3}>Run new incident with learned memory</StepRef>.
            </>
          )}
        </EmptyState>
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] gap-6">
            <table className="w-full text-[12.5px]">
              <thead>
                <tr className="border-b border-line text-left text-[11px] text-ink-faint">
                  <th className="py-1 font-normal">Agent</th>
                  <th className="py-1 text-right font-normal">Correct</th>
                  <th className="py-1 text-right font-normal">Result</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                <tr>
                  <td className="py-1.5 text-ink">Baseline (no memory)</td>
                  <td className="py-1.5 text-right text-[15px] font-semibold tabular-nums text-ink">
                    {s?.baseline_correct ?? 0}/{total}
                  </td>
                  <td className="py-1.5 text-right">
                    <ResultBadge ok={total > 0 && (s?.baseline_correct ?? 0) === total} />
                  </td>
                </tr>
                <tr>
                  <td className="py-1.5 text-ink">Rewind (with memory)</td>
                  <td className="py-1.5 text-right text-[15px] font-semibold tabular-nums text-ink">
                    {s?.rewind_correct ?? 0}/{total}
                  </td>
                  <td className="py-1.5 text-right">
                    <ResultBadge ok={total > 0 && (s?.rewind_correct ?? 0) === total} />
                  </td>
                </tr>
              </tbody>
            </table>
            <dl className="grid grid-cols-[80px_1fr] content-start gap-x-2 gap-y-0.5 text-[11px]">
              <dt className="text-ink-faint">Reasoning</dt>
              <dd className="flex min-w-0 items-center gap-1.5">
                <Mono className="truncate text-ink-muted" title={result.reasoning_provider}>
                  {result.reasoning_provider}
                </Mono>
                {fallback ? <Chip tone="amber">FALLBACK</Chip> : null}
              </dd>
              <dt className="text-ink-faint">Memory</dt>
              <dd className="flex min-w-0 items-center gap-1.5">
                <Mono className="truncate text-ink-muted">{result.memory_provider}</Mono>
                <Chip tone={modeTone(result.memory_mode)}>{result.memory_mode}</Chip>
              </dd>
              <dt className="text-ink-faint">Run</dt>
              <dd className="min-w-0 truncate">
                <Mono className="text-ink-muted" title={result.run_id}>
                  {result.run_id}
                </Mono>
              </dd>
              <dt className="text-ink-faint">Session</dt>
              <dd className="min-w-0 truncate">
                <Mono className="text-ink-muted" title={result.session_id}>
                  {result.session_id}
                </Mono>
              </dd>
              <dt className="text-ink-faint">Ran at</dt>
              <dd className="tabular-nums text-ink-muted">{fmtDateTime(result.created_at)}</dd>
            </dl>
          </div>
          {result.cases.map((c) => (
            <CaseBlock key={c.case_id} c={c} />
          ))}
        </div>
      )}
    </Panel>
  );
}
