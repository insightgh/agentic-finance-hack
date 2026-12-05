import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  ReactFlow,
  useReactFlow,
  type BuiltInEdge,
  type NodeMouseHandler,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Network } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import type { DependencyEdge, DependencyGraph as Graph, DependencyNode } from '../../types/api';
import { humanize } from '../../lib/format';
import { TONE } from '../../lib/status';
import { EmptyState, StepRef } from '../ui/EmptyState';
import { InlineError, Spinner } from '../ui/Misc';
import { Panel } from '../ui/Panel';
import { GraphNode, type RewindFlowNode } from './GraphNode';
import { layoutGraph } from './layout';
import { NodeDrawer } from './NodeDrawer';

const nodeTypes = { rewind: GraphNode };

const EDGE_COLOR: Record<string, string> = {
  affected: '#D63A2F', // negative-500
  repaired: '#13795B', // positive-600
  normal: '#98A2B3', // ink-dim
};

/** Re-fits the view when the graph structure changes or the pane is resized (not on status-only polls). */
function AutoFit({ structureKey, sizeKey }: { structureKey: string; sizeKey: string }) {
  const rf = useReactFlow();
  const first = useRef(true);
  useEffect(() => {
    // The initial fit is done by the `fitView` prop; afterwards re-fit once new nodes are measured.
    if (first.current) {
      first.current = false;
      return;
    }
    const t = setTimeout(() => {
      void rf.fitView({ padding: 0.05, duration: 350, maxZoom: 1.1 });
    }, 160);
    return () => clearTimeout(t);
  }, [structureKey, sizeKey, rf]);
  return null;
}

/** Tracks the rendered size of an element (rounded to 8px buckets to avoid churn). */
function useElementSize<T extends HTMLElement>(): [RefObject<T>, string] {
  const ref = useRef<T>(null);
  const [key, setKey] = useState('0x0');
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((entries) => {
      const r = entries[0]?.contentRect;
      if (!r) return;
      setKey(`${Math.round(r.width / 8)}x${Math.round(r.height / 8)}`);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, key];
}

function Legend() {
  const items: Array<[string, string, boolean?]> = [
    ['Normal', TONE.slate.dot],
    ['Evidence', TONE.blue.dot],
    ['Pending', TONE.amber.dot],
    ['Affected', TONE.red.dot],
    ['Invalidated', TONE.red.dot, true],
    ['Repaired', TONE.green.dot],
  ];
  return (
    <div className="pointer-events-none absolute bottom-2 left-2 z-10 rounded-md bg-panel/95 px-2.5 py-1.5 text-2xs text-ink-muted shadow-panel ring-1 ring-line">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        {items.map(([label, dot, dashed]) => (
          <span key={label} className="flex items-center gap-1">
            <span className={`inline-block h-2 w-2 rounded-full ${dot} ${dashed ? 'ring-1 ring-negative-100 ring-offset-1 ring-offset-panel' : ''}`} />
            {label}
          </span>
        ))}
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="flex items-center gap-1">
          <svg width="18" height="6" aria-hidden>
            <line x1="0" y1="3" x2="18" y2="3" stroke={EDGE_COLOR.affected} strokeWidth="1.5" strokeDasharray="4 3" />
          </svg>
          Affected path
        </span>
        <span className="flex items-center gap-1">
          <svg width="18" height="6" aria-hidden>
            <line x1="0" y1="3" x2="18" y2="3" stroke={EDGE_COLOR.repaired} strokeWidth="1.5" />
          </svg>
          Corrected
        </span>
        <span className="flex items-center gap-1">
          <svg width="18" height="6" aria-hidden>
            <line x1="0" y1="3" x2="18" y2="3" stroke={EDGE_COLOR.normal} strokeWidth="1.2" strokeDasharray="2 2" />
          </svg>
          Input or back-reference
        </span>
      </div>
    </div>
  );
}

export function DependencyGraph({
  graph,
  loading,
  error,
  incidentId,
  hasPayment,
  className = '',
}: {
  graph: Graph | undefined;
  loading: boolean;
  error: Error | null;
  incidentId: string | null;
  hasPayment: boolean;
  className?: string;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [containerRef, sizeKey] = useElementSize<HTMLDivElement>();

  const nodesById = useMemo(() => {
    const m = new Map<string, DependencyNode>();
    for (const n of graph?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [graph]);

  const validEdges = useMemo<DependencyEdge[]>(
    () => (graph?.edges ?? []).filter((e) => nodesById.has(e.source) && nodesById.has(e.target)),
    [graph, nodesById],
  );

  const layout = useMemo(() => layoutGraph(graph?.nodes ?? [], validEdges), [graph, validEdges]);

  // Fit view only when the *structure* changes (not on every status poll).
  const structureKey = useMemo(
    () =>
      [...nodesById.keys()].sort().join('|') + '#' + validEdges.map((e) => e.id).sort().join('|'),
    [nodesById, validEdges],
  );

  // Deselect when the node disappears (e.g. after a reset).
  useEffect(() => {
    if (selectedId && !nodesById.has(selectedId)) setSelectedId(null);
  }, [selectedId, nodesById]);

  const neighborhood = useMemo(() => {
    if (!selectedId) return null;
    const s = new Set<string>([selectedId]);
    for (const e of validEdges) {
      if (e.source === selectedId) s.add(e.target);
      if (e.target === selectedId) s.add(e.source);
    }
    return s;
  }, [selectedId, validEdges]);

  const roots = useMemo(() => new Set(graph?.root_ids ?? []), [graph]);

  const nodes = useMemo<RewindFlowNode[]>(
    () =>
      (graph?.nodes ?? []).map((n) => ({
        id: n.id,
        type: 'rewind' as const,
        position: layout.positions.get(n.id) ?? { x: 0, y: 0 },
        data: {
          node: n,
          selected: n.id === selectedId,
          dimmed: neighborhood ? !neighborhood.has(n.id) : false,
          isRoot: roots.has(n.id),
        },
        draggable: false,
        connectable: false,
        selectable: true,
        ariaLabel: `${n.type} ${n.label} — ${n.status}`,
      })),
    [graph, layout, selectedId, neighborhood, roots],
  );

  const edges = useMemo<BuiltInEdge[]>(
    () =>
      validEdges.map((e): BuiltInEdge => {
        const color = EDGE_COLOR[e.status] ?? EDGE_COLOR.normal;
        const route = layout.route(e);
        const touchesSelected = !!selectedId && (e.source === selectedId || e.target === selectedId);
        const dim = !!selectedId && !touchesSelected;
        const quiet = route !== 'forward' && e.status === 'normal';
        const base = {
          id: e.id,
          source: e.source,
          target: e.target,
          animated: e.status === 'affected',
          label: touchesSelected ? humanize(e.relationship) : undefined,
          labelStyle: { fill: '#475467', fontSize: 10, fontWeight: 500 },
          labelBgStyle: { fill: '#FFFFFF', fillOpacity: 0.95, stroke: '#E2E6EC', strokeWidth: 1 },
          labelBgPadding: [4, 2] as [number, number],
          labelBgBorderRadius: 3,
          style: {
            stroke: color,
            strokeWidth: e.status === 'normal' ? 1.4 : 2.2,
            strokeDasharray: quiet ? '3 3' : undefined,
            opacity: dim ? 0.15 : quiet ? 0.7 : 1,
          },
          markerEnd: { type: MarkerType.ArrowClosed, color, width: 12, height: 12 },
          zIndex: e.status === 'normal' ? 0 : 1,
          ariaLabel: `${e.relationship} (${e.status})`,
        };
        if (route === 'same') {
          // Same column: bracket out to the right and back in.
          return { ...base, type: 'smoothstep', sourceHandle: 'r-s', targetHandle: 'r-t', pathOptions: { offset: 22, borderRadius: 8 } };
        }
        if (route === 'backward') {
          return { ...base, type: 'default', sourceHandle: 'l-s', targetHandle: 'r-t' };
        }
        return { ...base, type: 'default', sourceHandle: 'r-s', targetHandle: 'l-t' };
      }),
    [validEdges, layout, selectedId],
  );

  const onNodeClick = useCallback<NodeMouseHandler<RewindFlowNode>>((_, n) => setSelectedId(n.id), []);
  const onClose = useCallback(() => setSelectedId(null), []);

  const counts = useMemo(() => {
    const c = { affected: 0, repaired: 0 };
    for (const n of graph?.nodes ?? []) {
      if (n.status === 'affected' || n.status === 'invalidated') c.affected++;
      if (n.status === 'repaired') c.repaired++;
    }
    return c;
  }, [graph]);

  const empty = (graph?.nodes ?? []).length === 0;

  return (
    <Panel
      title="Financial dependency graph"
      icon={<Network className="h-4 w-4 text-ink-faint" />}
      className={className}
      bodyClassName="relative"
      subtitle={
        graph?.traversal || incidentId ? (
          <span className="flex min-w-0 items-center gap-3">
            {graph?.traversal ? (
              <>
                <span>{humanize(graph.traversal.method)}</span>
                <span className="tabular-nums">Depth {graph.traversal.max_depth}</span>
                <span className="tabular-nums">{graph.traversal.visited} visited</span>
              </>
            ) : null}
            {incidentId ? (
              <span className="truncate font-mono" title={incidentId}>
                {incidentId}
              </span>
            ) : null}
          </span>
        ) : undefined
      }
      right={
        <>
          {counts.affected ? <span className="text-xs font-medium tabular-nums text-negative-600">{counts.affected} affected</span> : null}
          {counts.repaired ? <span className="text-xs font-medium tabular-nums text-positive-600">{counts.repaired} repaired</span> : null}
          {loading ? <Spinner /> : null}
        </>
      }
    >
      <div ref={containerRef} className="absolute inset-0">
        {empty ? (
          <div className="flex h-full items-center justify-center">
            {error ? (
              <InlineError error={error} className="mx-6" />
            ) : loading ? (
              <EmptyState title="Loading dependency graph…" compact />
            ) : (
              <EmptyState title="No dependencies traced yet">
                {hasPayment ? (
                  <>Press <StepRef n={2}>Submit corrected remittance</StepRef> to trace the impact.</>
                ) : (
                  <>
                    Press <StepRef n={1}>Create financial incident</StepRef> to see every record affected by PAY-9001.
                  </>
                )}
              </EmptyState>
            )}
          </div>
        ) : (
          <ReactFlow<RewindFlowNode, BuiltInEdge>
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodeClick={onNodeClick}
            onPaneClick={onClose}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable
            fitView
            fitViewOptions={{ padding: 0.05, maxZoom: 1.1 }}
            minZoom={0.2}
            maxZoom={1.8}
            colorMode="light"
            className="rewind-flow"
          >
            <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="#C8D0DA" />
            <Controls showInteractive={false} position="top-right" />
            <AutoFit structureKey={structureKey} sizeKey={sizeKey} />
          </ReactFlow>
        )}
        {!empty ? <Legend /> : null}
      </div>
      <NodeDrawer
        node={selectedId ? (nodesById.get(selectedId) ?? null) : null}
        nodes={nodesById}
        edges={validEdges}
        onClose={onClose}
        onSelect={setSelectedId}
      />
    </Panel>
  );
}
