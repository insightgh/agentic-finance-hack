import { ArrowDown, Activity } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { AgentEvent } from '../types/api';
import { fmtTime, humanize } from '../lib/format';
import { levelTone, TONE } from '../lib/status';
import { EmptyState, StepRef } from './ui/EmptyState';
import { InlineError } from './ui/Misc';
import { Panel } from './ui/Panel';

/** Agent name label. Rewind and the human approver get colour; the business agents stay neutral. */
const AGENTS: Record<string, { cls: string; label: string }> = {
  rewind: { cls: 'text-brand-600', label: 'Rewind' },
  accounting: { cls: 'text-ink-muted', label: 'Accounting' },
  collections: { cls: 'text-ink-muted', label: 'Collections' },
  treasury: { cls: 'text-ink-muted', label: 'Treasury' },
  policy: { cls: 'text-ink-muted', label: 'Policy' },
  human: { cls: 'text-warning-700', label: 'Human' },
  system: { cls: 'text-ink-faint', label: 'System' },
};

function AgentLabel({ agent }: { agent: string }) {
  const a = AGENTS[agent] ?? { cls: 'text-ink-muted', label: agent };
  return <span className={`shrink-0 text-[11.5px] font-semibold ${a.cls}`}>{a.label}</span>;
}

/** One coloured left marker per severity. */
const LEVEL_BAR: Record<string, string> = {
  info: 'bg-line',
  success: 'bg-positive-500',
  warning: 'bg-warning-500',
  error: 'bg-negative-500',
};

function EventRow({ ev, fresh }: { ev: AgentEvent; fresh: boolean }) {
  const [open, setOpen] = useState(false);
  const tone = levelTone(ev.level);
  const hasData = ev.data && typeof ev.data === 'object' && Object.keys(ev.data).length > 0;
  return (
    <li className={`relative py-1.5 pl-4 pr-3 ${fresh ? 'animate-fade-up' : ''}`}>
      <span className={`absolute bottom-1.5 left-1.5 top-1.5 w-[2px] rounded ${LEVEL_BAR[ev.level] ?? LEVEL_BAR.info}`} aria-hidden />
      <div className="flex items-baseline gap-2">
        <span className="shrink-0 text-[11px] tabular-nums text-ink-faint">{fmtTime(ev.ts)}</span>
        <AgentLabel agent={ev.agent} />
        {ev.stage ? <span className="truncate text-[11px] text-ink-faint">{humanize(ev.stage)}</span> : null}
        <span className="ml-auto shrink-0 text-[10.5px] tabular-nums text-ink-dim">#{ev.seq}</span>
      </div>
      <div className={`mt-0.5 text-[12.5px] leading-snug ${ev.level === 'info' ? 'text-ink' : `font-medium ${TONE[tone].textStrong}`}`}>
        {ev.title}
      </div>
      {ev.detail ? <div className="mt-0.5 break-words text-[11.5px] leading-snug text-ink-muted">{ev.detail}</div> : null}
      {hasData ? (
        <div className="mt-0.5">
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            className="text-[11px] text-ink-faint underline-offset-2 hover:text-ink-muted hover:underline"
            aria-expanded={open}
            title={ev.type}
          >
            {open ? 'Hide data' : 'Show data'}
          </button>
          {open ? (
            <pre className="mt-1 max-h-48 overflow-auto rounded bg-sunken p-2 font-mono text-[10.5px] leading-relaxed text-ink-muted">
              {ev.type}
              {'\n'}
              {JSON.stringify(ev.data, null, 2)}
            </pre>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

export function ActivityFeed({
  events,
  loading,
  error,
  live,
  className = '',
}: {
  events: AgentEvent[];
  loading: boolean;
  error: Error | null;
  live: boolean;
  className?: string;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const atBottomRef = useRef(true);
  const [showJump, setShowJump] = useState(false);
  const seenRef = useRef<number>(0);
  const [freshFrom, setFreshFrom] = useState<number>(Number.POSITIVE_INFINITY);

  const lastSeq = events.length ? events[events.length - 1].seq : 0;

  useEffect(() => {
    // Only animate events that arrive after the initial load.
    if (seenRef.current === 0 && lastSeq > 0) {
      seenRef.current = lastSeq;
      return;
    }
    if (lastSeq > seenRef.current) {
      setFreshFrom(seenRef.current + 1);
      seenRef.current = lastSeq;
    } else if (lastSeq < seenRef.current) {
      seenRef.current = lastSeq;
    }
  }, [lastSeq]);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (atBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    } else if (events.length) {
      setShowJump(true);
    }
  }, [lastSeq, events.length]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    atBottomRef.current = atBottom;
    if (atBottom) setShowJump(false);
  };

  const jump = () => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    atBottomRef.current = true;
    setShowJump(false);
  };

  return (
    <Panel
      title="Agent activity"
      icon={<Activity className="h-4 w-4" />}
      className={className}
      bodyClassName="relative flex flex-col"
      right={
        <span className="flex items-center gap-1.5 text-xs text-ink-faint" title={live ? 'Live' : error ? 'Disconnected' : 'Idle'}>
          <span className={`h-1.5 w-1.5 rounded-full ${live ? 'animate-pulse bg-positive-500' : error ? 'bg-negative-500' : 'bg-ink-dim'}`} />
          <span className="tabular-nums">{events.length} events</span>
        </span>
      }
    >
      <div ref={scrollRef} onScroll={onScroll} className="min-h-0 flex-1 overflow-y-auto" aria-live="polite">
        {events.length === 0 ? (
          error ? (
            <div className="p-4">
              <InlineError error={error} />
            </div>
          ) : loading ? (
            <EmptyState title="Loading events…" compact />
          ) : (
            <EmptyState icon={<Activity className="h-5 w-5" />} title="No agent activity yet">
              Run <StepRef n={1}>Create financial incident</StepRef>, then <StepRef n={2}>Submit corrected remittance</StepRef>.
            </EmptyState>
          )
        ) : (
          <ol className="divide-y divide-line/70">
            {events.map((ev) => (
              <EventRow key={ev.seq} ev={ev} fresh={ev.seq >= freshFrom} />
            ))}
          </ol>
        )}
      </div>
      {showJump ? (
        <button
          type="button"
          onClick={jump}
          className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1 rounded-md bg-panel px-3 py-1 text-xs text-ink ring-1 ring-inset ring-line shadow-pop hover:bg-raised"
        >
          <ArrowDown className="h-3 w-3" /> New events
        </button>
      ) : null}
      {error && events.length > 0 ? (
        <div className="border-t border-line px-3 py-1.5 text-[11px] text-negative-600">{error.message}</div>
      ) : null}
    </Panel>
  );
}
