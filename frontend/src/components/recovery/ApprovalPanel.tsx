import { ShieldAlert } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import type { Approval, Evidence, FeedbackType, RecoveryPlan } from '../../types/api';
import { fmtCountdown, fmtDateTime, humanize, money } from '../../lib/format';
import { useNow } from '../../hooks/useNow';
import { Chip } from '../ui/Chip';
import { Btn, Mono } from '../ui/Misc';

const FEEDBACK_OPTIONS: Array<{ value: FeedbackType; label: string; hint: string }> = [
  { value: 'ONE_TIME_APPROVAL', label: 'One-time approval', hint: 'Approve this correction only' },
  { value: 'FACTUAL_CORRECTION', label: 'Factual correction', hint: 'The evidence is right; record it as a fact' },
  { value: 'NOTIFICATION_PREFERENCE', label: 'Notification preference', hint: 'Advisory preference about how to be notified' },
];

function midTrunc(s: string | null | undefined, keep = 8): string {
  if (!s) return '—';
  const h = s.startsWith('sha256:') ? s.slice(7) : s;
  return h.length > keep * 2 + 1 ? `${h.slice(0, keep)}…${h.slice(-keep)}` : h;
}

function Countdown({ expiresAt }: { expiresAt: string }) {
  const now = useNow(1000);
  const left = new Date(expiresAt).getTime() - now;
  const valid = Number.isFinite(left);
  return (
    <span className={`tabular-nums ${valid && left < 60_000 ? 'text-negative-600' : 'text-warning-700'}`}>
      {valid ? fmtCountdown(left) : '—'}
    </span>
  );
}

function Field({ k, children }: { k: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-ink-faint">{k}</dt>
      <dd className="min-w-0 truncate text-ink">{children}</dd>
    </>
  );
}

export function ApprovalPanel({
  approval,
  plans,
  evidence,
  pending,
  onApprove,
  onReject,
}: {
  approval: Approval;
  plans: RecoveryPlan[];
  evidence: Evidence[];
  pending: 'approve' | 'reject' | null;
  onApprove: (feedbackType: FeedbackType, note: string) => void;
  onReject: (reason: string) => void;
}) {
  const [feedbackType, setFeedbackType] = useState<FeedbackType>('ONE_TIME_APPROVAL');
  const [note, setNote] = useState('');
  const plan = plans.find((p) => p.plan_id === approval.plan_id);
  const inputCls =
    'rounded-md border border-line bg-panel px-2 text-xs text-ink placeholder:text-ink-dim focus:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-100';

  return (
    <div className="rounded-lg border border-warning-100 bg-panel shadow-panel">
      <div className="flex items-center gap-2 border-b border-line bg-warning-50 px-4 py-2.5">
        <ShieldAlert className="h-4 w-4 text-warning-600" />
        <h3 className="text-[13px] font-semibold text-ink">Approval required</h3>
        <Chip tone="amber" dot>
          {approval.status}
        </Chip>
        <span className="ml-auto text-[11.5px] text-ink-muted">
          Expires in <Countdown expiresAt={approval.expires_at} />
        </span>
      </div>
      <div className="grid grid-cols-[1.25fr_1fr] gap-5 p-4">
        <div className="min-w-0 space-y-4">
          <p className="text-[15px] font-medium leading-snug text-ink">{approval.question}</p>

          <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1 text-[12px]">
            <Field k="Amount">
              <span className="font-semibold tabular-nums">{money(approval.amount_cents)}</span>
            </Field>
            <Field k="Plan">{plan ? `Plan ${plan.label}: ${plan.strategy_name}` : <Mono>{approval.plan_id}</Mono>}</Field>
            <Field k="Required role">{approval.required_role}</Field>
            <Field k="Plan hash">
              <Mono className="text-ink-muted" title={approval.plan_hash}>
                {midTrunc(approval.plan_hash)}
              </Mono>
            </Field>
            <Field k="State version">
              <span className="tabular-nums">v{approval.state_version}</span>
            </Field>
            <Field k="Expires">
              <span className="tabular-nums text-ink-muted">{fmtDateTime(approval.expires_at)}</span>
            </Field>
            <Field k="Approval ID">
              <Mono className="text-ink-muted" title={approval.approval_id}>
                {approval.approval_id}
              </Mono>
            </Field>
          </dl>

          {approval.reasons?.length ? (
            <div>
              <div className="mb-1 text-xs font-medium text-ink">Why approval is needed</div>
              <ul className="list-disc space-y-0.5 pl-4 text-[12px] text-ink-muted marker:text-warning-500">
                {approval.reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {approval.expected_outcome?.length ? (
            <div>
              <div className="mb-1 text-xs font-medium text-ink">Expected outcome</div>
              <ul className="list-disc space-y-0.5 pl-4 text-[12px] text-ink-muted marker:text-ink-dim">
                {approval.expected_outcome.map((o, i) => (
                  <li key={i}>{o}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {evidence.length ? (
            <div>
              <div className="mb-1 text-xs font-medium text-ink">Evidence</div>
              <ul className="space-y-0.5 text-[11.5px] text-ink-muted">
                {evidence.map((e) => (
                  <li key={e.evidence_id} className="flex items-center gap-2">
                    <Mono className="text-ink">{e.evidence_id}</Mono>
                    <span>{humanize(e.source_type)}</span>
                    <Chip tone={e.verified ? 'green' : 'amber'}>{e.verified ? 'verified' : 'unverified'}</Chip>
                    {e.content?.invoice_id ? (
                      <span>
                        says <Mono className="text-ink">{e.content.invoice_id}</Mono>
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
        <form
          className="flex min-w-0 flex-col gap-2 self-start border-l border-line pl-5"
          onSubmit={(e) => {
            e.preventDefault();
            onApprove(feedbackType, note);
          }}
        >
          <label className="text-[11.5px] font-medium text-ink-muted" htmlFor="feedback-type">
            Feedback type
          </label>
          <select
            id="feedback-type"
            value={feedbackType}
            onChange={(e) => setFeedbackType(e.target.value as FeedbackType)}
            className={`h-8 ${inputCls}`}
          >
            {FEEDBACK_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}: {o.hint}
              </option>
            ))}
          </select>
          <label className="mt-1 text-[11.5px] font-medium text-ink-muted" htmlFor="approval-note">
            Note (optional)
          </label>
          <textarea
            id="approval-note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            placeholder="e.g. Confirmed with Meridian AP team"
            className={`resize-none py-1.5 ${inputCls}`}
          />
          <div className="mt-1 flex gap-2">
            <Btn type="submit" variant="primary" size="lg" className="flex-1" loading={pending === 'approve'} disabled={pending !== null}>
              Approve this correction
            </Btn>
            <Btn variant="secondary" size="lg" onClick={() => onReject(note)} loading={pending === 'reject'} disabled={pending !== null}>
              Reject
            </Btn>
          </div>
          <p className="text-[11px] leading-snug text-ink-faint">
            Applies to this correction only. Standing policy changes need policy administration.
          </p>
          <p className="text-[11px] text-ink-dim">Requested {fmtDateTime(approval.created_at)}</p>
        </form>
      </div>
    </div>
  );
}
