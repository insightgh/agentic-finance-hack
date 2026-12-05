import { RefreshCw, TriangleAlert } from 'lucide-react';
import type { ReactNode } from 'react';
import type { Incident, MemoryRecord, MemoryResponse, MemoryUpdate } from '../../types/api';
import { fmtDateTime, humanize } from '../../lib/format';
import { memoryStatusTone, modeTone, syncTone } from '../../lib/status';
import { Chip } from '../ui/Chip';
import { EmptyState, StepRef } from '../ui/EmptyState';
import { Btn, InlineError, Mono, Spinner } from '../ui/Misc';
import { Panel } from '../ui/Panel';

function pickBefore(records: MemoryRecord[], update: MemoryUpdate | null, incident: Incident | null): MemoryRecord | null {
  const heuristics = records.filter((r) => r.memory_type === 'HEURISTIC');
  const byIds = (ids: string[] | undefined) => (ids ?? []).map((id) => records.find((r) => r.memory_id === id)).find(Boolean) ?? null;
  return (
    byIds(update?.superseded_memory_ids) ??
    byIds(incident?.root_memory_ids) ??
    heuristics.find((h) => h.status === 'SUPERSEDED') ??
    heuristics[0] ??
    null
  );
}

function pickLesson(records: MemoryRecord[], update: MemoryUpdate | null, incident: Incident | null): MemoryRecord | null {
  const lessons = records.filter((r) => r.memory_type === 'LESSON');
  if (update?.lesson_memory_id) {
    const r = records.find((x) => x.memory_id === update.lesson_memory_id);
    if (r) return r;
  }
  if (incident) {
    const r = lessons.find((x) => x.incident_id === incident.incident_id);
    if (r) return r;
  }
  return lessons.length ? [...lessons].sort((a, b) => (a.created_at < b.created_at ? 1 : -1))[0] : null;
}

function midTrunc(s: string | null | undefined, keep = 10): string {
  if (!s) return '—';
  return s.length > keep * 2 + 1 ? `${s.slice(0, keep)}…${s.slice(-keep)}` : s;
}

function ProvRow({ k, v }: { k: string; v: ReactNode }) {
  return (
    <>
      <dt className="text-ink-faint">{k}</dt>
      <dd className="min-w-0 break-words text-ink-muted">{v}</dd>
    </>
  );
}

export function MemoryEvolution({
  memory,
  loading,
  error,
  memoryUpdate,
  incident,
  onRetrySync,
  syncing,
}: {
  memory: MemoryResponse | undefined;
  loading: boolean;
  error: Error | null;
  memoryUpdate: MemoryUpdate | null;
  incident: Incident | null;
  onRetrySync: () => void;
  syncing: boolean;
}) {
  const records = memory?.records ?? [];
  const before = pickBefore(records, memoryUpdate, incident);
  const lesson = pickLesson(records, memoryUpdate, incident);
  const lessonText = lesson?.content ?? memoryUpdate?.lesson ?? null;
  const outboxOpen = (memory?.outbox ?? []).filter((o) => o.status !== 'DONE');
  const syncPending =
    memoryUpdate?.status === 'PENDING' ||
    memoryUpdate?.status === 'FAILED' ||
    incident?.status === 'MEMORY_SYNC_PENDING' ||
    lesson?.sync_status === 'PENDING' ||
    lesson?.sync_status === 'FAILED' ||
    outboxOpen.length > 0;
  const lastError = memoryUpdate?.last_error ?? outboxOpen.find((o) => o.last_error)?.last_error ?? null;
  const superseded = before?.status === 'SUPERSEDED';
  const others = records.filter((r) => r.memory_id !== before?.memory_id && r.memory_id !== lesson?.memory_id);

  return (
    <Panel
      title="Memory evolution"
      bodyClassName="p-4"
      right={
        memory ? (
          <span className="flex items-center gap-1.5 text-[11px] text-ink-faint">
            <Mono className="text-ink-muted">{memory.provider.name}</Mono>
            <Chip tone={modeTone(memory.provider.mode)}>{memory.provider.mode}</Chip>
            {memory.provider.dataset ? <Mono className="text-ink-faint">{memory.provider.dataset}</Mono> : null}
          </span>
        ) : loading ? (
          <Spinner />
        ) : null
      }
    >
      {!memory ? (
        error ? (
          <InlineError error={error} />
        ) : (
          <EmptyState title="Loading memory…" compact />
        )
      ) : (
        <>
          {syncPending ? (
            <div className="mb-4 flex items-start gap-3 rounded-md bg-warning-50 px-3 py-2.5 ring-1 ring-inset ring-warning-100">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warning-600" />
              <div className="min-w-0 flex-1 text-xs">
                <div className="font-mono text-[12px] font-semibold text-warning-700">MEMORY_SYNC_PENDING</div>
                <div className="mt-0.5 text-ink-muted">
                  The ledger correction is committed, but the memory provider has not confirmed the lesson. It stays queued and is not
                  reported as learned until sync succeeds.
                </div>
                {lastError ? <div className="mt-1 break-words font-mono text-[11px] text-negative-600">Last error: {lastError}</div> : null}
                {outboxOpen.length ? (
                  <ul className="mt-1 space-y-0.5 text-[11px] text-ink-faint">
                    {outboxOpen.map((o) => (
                      <li key={o.outbox_id} className="flex gap-3">
                        <Mono>{o.outbox_id}</Mono>
                        <span>{o.status}</span>
                        <span className="tabular-nums">
                          {o.retry_count} retr{o.retry_count === 1 ? 'y' : 'ies'}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
              <Btn variant="secondary" onClick={onRetrySync} loading={syncing} title="POST /api/memory/sync">
                {!syncing ? <RefreshCw className="h-3.5 w-3.5" /> : null}
                Retry memory sync
              </Btn>
            </div>
          ) : memoryUpdate?.status === 'SYNCED_PARTIAL' ? (
            <div className="mb-4 flex items-start gap-3 rounded-md bg-warning-50 px-3 py-2.5 ring-1 ring-inset ring-warning-100">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warning-600" />
              <div className="min-w-0 flex-1 text-xs">
                <div className="font-mono text-[12px] font-semibold text-warning-700">SYNCED_PARTIAL</div>
                <div className="mt-0.5 text-ink-muted">
                  The lesson is stored, but the memory provider did not confirm the old heuristic as superseded. The local registry is
                  authoritative.
                </div>
                {memoryUpdate.last_error ? (
                  <div className="mt-1 break-words font-mono text-[11px] text-negative-600">Last error: {memoryUpdate.last_error}</div>
                ) : null}
              </div>
            </div>
          ) : null}

          <div className="grid grid-cols-2 divide-x divide-line">
            {/* Before */}
            <div className="min-w-0 pr-5">
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-ink">Before</span>
                {before ? (
                  <>
                    <Chip tone={memoryStatusTone(before.status)}>{before.status}</Chip>
                    <span className="text-[11px] text-ink-faint">{humanize(before.memory_type)}</span>
                  </>
                ) : null}
              </div>
              {before ? (
                <>
                  <p className={`mt-2 text-[13px] leading-relaxed ${superseded ? 'text-ink-faint line-through decoration-ink-dim' : 'text-ink'}`}>
                    {before.content}
                  </p>
                  <dl className="mt-3 grid grid-cols-[96px_1fr] gap-x-2 gap-y-0.5 text-[11px]">
                    <ProvRow k="Memory" v={<Mono>{before.memory_id}</Mono>} />
                    {before.superseded_by ? <ProvRow k="Superseded by" v={<Mono className="text-ink">{before.superseded_by}</Mono>} /> : null}
                    {before.scope?.applies_to ? <ProvRow k="Scope" v={String(before.scope.applies_to)} /> : null}
                    <ProvRow k="Sync" v={<Chip tone={syncTone(before.sync_status)}>{before.sync_status}</Chip>} />
                  </dl>
                  {!superseded ? <div className="mt-2 text-[11px] text-ink-faint">Currently trusted by the accounting agent.</div> : null}
                </>
              ) : (
                <div className="mt-2 text-xs text-ink-faint">No heuristic memory recorded for this tenant.</div>
              )}
            </div>

            {/* After */}
            <div className="min-w-0 pl-5">
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-ink">After</span>
                {lesson ? (
                  <>
                    <Chip tone={memoryStatusTone(lesson.status)}>{lesson.status}</Chip>
                    <span className="text-[11px] text-ink-faint">{humanize(lesson.memory_type)}</span>
                  </>
                ) : memoryUpdate ? (
                  <Chip tone={syncTone(memoryUpdate.status)}>{memoryUpdate.status}</Chip>
                ) : null}
              </div>
              {lessonText ? (
                <>
                  <p className="mt-2 text-[13px] leading-relaxed text-ink">{lessonText}</p>
                  <dl className="mt-3 grid grid-cols-[96px_1fr] gap-x-2 gap-y-0.5 text-[11px]">
                    <ProvRow k="Memory" v={<Mono>{lesson?.memory_id ?? memoryUpdate?.lesson_memory_id ?? '—'}</Mono>} />
                    <ProvRow k="Incident" v={<Mono>{lesson?.incident_id ?? incident?.incident_id ?? '—'}</Mono>} />
                    <ProvRow
                      k="Evidence"
                      v={lesson?.source_evidence_ids?.length ? <Mono>{lesson.source_evidence_ids.join(', ')}</Mono> : '—'}
                    />
                    <ProvRow
                      k="Provider"
                      v={
                        <span className="flex items-center gap-1.5">
                          <Mono>{memoryUpdate?.provider ?? memory.provider.name}</Mono>
                          <Chip tone={modeTone(memoryUpdate?.mode ?? memory.provider.mode)}>{memoryUpdate?.mode ?? memory.provider.mode}</Chip>
                        </span>
                      }
                    />
                    <ProvRow k="Dataset" v={<Mono>{lesson?.cognee_dataset ?? memoryUpdate?.dataset ?? memory.provider.dataset ?? '—'}</Mono>} />
                    {lesson?.cognee_reference || memoryUpdate?.reference ? (
                      <ProvRow
                        k="Reference"
                        v={
                          <Mono title={lesson?.cognee_reference ?? memoryUpdate?.reference ?? undefined}>
                            {midTrunc(lesson?.cognee_reference ?? memoryUpdate?.reference)}
                          </Mono>
                        }
                      />
                    ) : null}
                    <ProvRow
                      k="Sync status"
                      v={<Chip tone={syncTone(lesson?.sync_status ?? memoryUpdate?.status)}>{lesson?.sync_status ?? memoryUpdate?.status ?? '—'}</Chip>}
                    />
                    <ProvRow
                      k="improve()"
                      v={
                        memoryUpdate ? (
                          memoryUpdate.improve_called ? (
                            <span className="text-positive-700">
                              Called{memoryUpdate.improve_status ? ` (${memoryUpdate.improve_status})` : ''}
                            </span>
                          ) : (
                            <span className="text-ink-faint">
                              Not called
                              {memoryUpdate.improve_detail ? `: ${memoryUpdate.improve_detail}` : memoryUpdate.improve_status ? ` (${memoryUpdate.improve_status})` : ''}
                            </span>
                          )
                        ) : (
                          '—'
                        )
                      }
                    />
                    {memoryUpdate ? <ProvRow k="Attempts" v={<span className="tabular-nums">{memoryUpdate.attempts}</span>} /> : null}
                    {lesson ? (
                      <ProvRow
                        k="Can authorize"
                        v={lesson.can_authorize ? <span className="text-warning-700">Yes</span> : <span>No, advisory memory only</span>}
                      />
                    ) : null}
                    {lesson ? <ProvRow k="Created" v={fmtDateTime(lesson.created_at)} /> : null}
                  </dl>
                </>
              ) : (
                <div className="mt-2 text-xs leading-relaxed text-ink-faint">
                  No validated lesson yet. After <StepRef n={2}>Submit corrected remittance</StepRef>, Rewind writes a lesson only once the
                  correction is validated and committed.
                </div>
              )}
            </div>
          </div>

          {others.length ? (
            <details className="group mt-4 border-t border-line pt-3">
              <summary className="cursor-pointer list-none text-xs text-ink-muted hover:text-ink">
                Other memory records ({others.length}) <span className="inline-block group-open:rotate-90">›</span>
              </summary>
              <ul className="mt-1.5 divide-y divide-line">
                {others.map((r) => (
                  <li key={r.memory_id} className="flex items-center gap-2 py-1 text-[11px]">
                    <Chip tone={memoryStatusTone(r.status)}>{r.status}</Chip>
                    <span className="shrink-0 text-ink-faint">{humanize(r.memory_type)}</span>
                    <span className={`min-w-0 flex-1 truncate ${r.status === 'SUPERSEDED' ? 'text-ink-faint line-through' : 'text-ink-muted'}`} title={r.content}>
                      {r.content}
                    </span>
                    <Chip tone={syncTone(r.sync_status)}>{r.sync_status}</Chip>
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
          {error ? <InlineError error={error} className="mt-3" /> : null}
        </>
      )}
    </Panel>
  );
}
