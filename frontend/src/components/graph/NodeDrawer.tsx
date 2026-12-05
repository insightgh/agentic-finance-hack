import { ArrowLeft, ArrowRight, X } from 'lucide-react';
import { useEffect, type ReactNode } from 'react';
import type { DependencyEdge, DependencyNode } from '../../types/api';
import { humanize, isCentsKey, money } from '../../lib/format';
import { nodeTone, type Tone } from '../../lib/status';
import { Chip } from '../ui/Chip';
import { Mono } from '../ui/Misc';
import { nodeTypeIcon, nodeTypeLabel } from './nodeMeta';

const EXPLAIN_BG: Record<Tone, string> = {
  red: 'bg-negative-50',
  amber: 'bg-warning-50',
  green: 'bg-positive-50',
  blue: 'bg-info-50',
  slate: 'bg-raised',
  gray: 'bg-raised',
};

function sentence(s: string): string {
  return s ? s[0].toUpperCase() + s.slice(1) : s;
}

/** Shortens long machine IDs in the middle; callers keep the full value in `title`. */
function middleTruncate(v: string, max = 40): string {
  if (v.length <= max) return v;
  const keep = Math.floor((max - 1) / 2);
  return `${v.slice(0, keep)}…${v.slice(-keep)}`;
}

function renderValue(key: string, value: unknown): ReactNode {
  if (value === null || value === undefined) return <span className="text-ink-dim">—</span>;
  if (typeof value === 'boolean') {
    return <Chip tone={value ? 'green' : 'gray'}>{String(value)}</Chip>;
  }
  if (typeof value === 'number') {
    if (isCentsKey(key)) {
      return (
        <span className="tabular-nums text-ink">
          {money(value)} <span className="text-ink-faint">({value.toLocaleString('en-US')}¢)</span>
        </span>
      );
    }
    return <span className="tabular-nums text-ink">{value.toLocaleString('en-US')}</span>;
  }
  if (typeof value === 'string') {
    const looksId = /^[A-Z]{2,}-[\w-]+$/.test(value) || /^[0-9a-f]{24,}$/i.test(value) || value.startsWith('sha256');
    return looksId ? (
      <span title={value}>
        <Mono className="text-ink">{middleTruncate(value)}</Mono>
      </span>
    ) : <span className="whitespace-pre-wrap break-words text-ink">{value}</span>;
  }
  if (Array.isArray(value) && value.every((v) => typeof v === 'string' || typeof v === 'number')) {
    if (!value.length) return <span className="text-ink-dim">[]</span>;
    return (
      <span className="flex flex-wrap gap-1">
        {value.map((v, i) => (
          <span key={i} className="rounded bg-sunken px-1 font-mono text-2xs text-ink-muted">
            {String(v)}
          </span>
        ))}
      </span>
    );
  }
  return (
    <pre className="max-h-64 overflow-auto rounded bg-sunken p-2 font-mono text-[10.5px] leading-relaxed text-ink-muted">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function NodeDrawer({
  node,
  nodes,
  edges,
  onClose,
  onSelect,
}: {
  node: DependencyNode | null;
  nodes: Map<string, DependencyNode>;
  edges: DependencyEdge[];
  onClose: () => void;
  onSelect: (id: string) => void;
}) {
  useEffect(() => {
    if (!node) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [node, onClose]);

  if (!node) return null;
  const tone = nodeTone(node.status);
  const data = node.data ?? {};
  const explanation = typeof data.explanation === 'string' ? data.explanation : null;
  const entries = Object.entries(data).filter(([k]) => k !== 'explanation');
  const incoming = edges.filter((e) => e.target === node.id);
  const outgoing = edges.filter((e) => e.source === node.id);

  const edgeRow = (e: DependencyEdge, dir: 'in' | 'out') => {
    const otherId = dir === 'in' ? e.source : e.target;
    const other = nodes.get(otherId);
    const relCls = e.status === 'affected' ? 'text-negative-600' : e.status === 'repaired' ? 'text-positive-600' : 'text-ink-faint';
    return (
      <li key={e.id}>
        <button
          type="button"
          onClick={() => onSelect(otherId)}
          className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs hover:bg-raised"
        >
          {dir === 'in' ? <ArrowLeft className="h-3 w-3 shrink-0 text-ink-dim" /> : <ArrowRight className="h-3 w-3 shrink-0 text-ink-dim" />}
          <span className="min-w-0 flex-1 truncate text-ink">{other?.label ?? otherId}</span>
          <span className={`shrink-0 text-2xs ${relCls}`}>{humanize(e.relationship)}</span>
        </button>
      </li>
    );
  };

  return (
    <aside
      role="dialog"
      aria-label={`Details for ${node.label}`}
      className="fixed bottom-0 right-0 top-0 z-50 flex w-[440px] max-w-[92vw] animate-slide-in flex-col border-l border-line bg-panel shadow-pop"
    >
      <div className="flex items-start gap-3 border-b border-line px-5 py-4">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-xs text-ink-faint">
            {nodeTypeIcon(node.type)}
            <span>{sentence(nodeTypeLabel(node.type))}</span>
          </div>
          <div className="mt-0.5 text-base font-semibold text-ink">{node.label}</div>
          {node.subtitle ? <div className="text-xs text-ink-muted">{node.subtitle}</div> : null}
          <div className="mt-2 flex min-w-0 items-center gap-2">
            <Chip tone={tone} dot>
              {node.status}
            </Chip>
            <span title={node.id} className="min-w-0 truncate">
              <Mono className="text-ink-faint">{middleTruncate(node.id)}</Mono>
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close details"
          className="rounded-md p-1 text-ink-faint hover:bg-raised hover:text-ink"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {explanation ? (
          <div className={`mb-4 rounded-md px-3 py-2.5 text-[13px] leading-relaxed text-ink ${EXPLAIN_BG[tone]}`}>
            {explanation}
          </div>
        ) : null}
        {entries.length ? (
          <dl className="divide-y divide-line text-xs">
            {entries.map(([k, v]) => (
              <div key={k} className="grid grid-cols-[136px_1fr] gap-3 py-2">
                <dt className="truncate text-ink-faint" title={k}>
                  {humanize(k)}
                </dt>
                <dd className="min-w-0">{renderValue(k, v)}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <div className="text-xs text-ink-faint">No additional data for this node.</div>
        )}
        {incoming.length || outgoing.length ? (
          <div className="mt-6">
            <div className="mb-1 text-xs font-semibold text-ink">Connections</div>
            <ul className="space-y-0.5">
              {incoming.map((e) => edgeRow(e, 'in'))}
              {outgoing.map((e) => edgeRow(e, 'out'))}
            </ul>
          </div>
        ) : null}
      </div>
    </aside>
  );
}
