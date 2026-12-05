import type { DependencyEdge, DependencyNode, DependencyNodeType } from '../../types/api';

export const NODE_W = 164;
export const NODE_H = 56;
const GAP_X = 30;
const GAP_Y = 12;

/**
 * Base left→right layer per node type (spec order):
 * memory/evidence → agent_action → allocation/payment/journal_entry → invoice → collection_action/forecast → incident/recovery/lesson
 */
const TYPE_LAYER: Record<DependencyNodeType, number> = {
  memory: 0,
  evidence: 0,
  agent_action: 1,
  payment: 2,
  allocation: 2,
  journal_entry: 2,
  invoice: 3,
  collection_action: 4,
  forecast: 4,
  incident: 5,
  recovery: 5,
  lesson: 5,
};

const TYPE_ORDER: DependencyNodeType[] = [
  'memory',
  'evidence',
  'payment',
  'agent_action',
  'allocation',
  'journal_entry',
  'invoice',
  'collection_action',
  'forecast',
  'incident',
  'recovery',
  'lesson',
];

function typeLayer(t: string): number {
  return (TYPE_LAYER as Record<string, number>)[t] ?? 5;
}

function typeRank(t: string): number {
  const i = (TYPE_ORDER as string[]).indexOf(t);
  return i === -1 ? TYPE_ORDER.length : i;
}

export type EdgeRoute = 'forward' | 'backward' | 'same';

export interface LayoutResult {
  positions: Map<string, { x: number; y: number }>;
  column: Map<string, number>;
  route: (e: DependencyEdge) => EdgeRoute;
}

/**
 * Deterministic layered layout (no external library):
 * 1. Each node's layer comes from its type (TYPE_LAYER).
 * 2. Pure source nodes (no incoming edges, e.g. a payment that triggered an agent action) are pulled
 *    left to sit just before their earliest target, so input → action edges read left→right.
 * 3. Within a column nodes are ordered by the barycenter of neighbours in earlier columns, then of
 *    neighbours in the same column (keeps linked entries adjacent), then type order, then id.
 * Positions depend only on the node/edge sets, so polling never makes the graph jump.
 */
export function layoutGraph(nodes: DependencyNode[], edges: DependencyEdge[]): LayoutResult {
  const ids = new Set(nodes.map((n) => n.id));
  const validEdges = edges.filter((e) => ids.has(e.source) && ids.has(e.target) && e.source !== e.target);

  const layer = new Map<string, number>();
  for (const n of nodes) layer.set(n.id, typeLayer(n.type));

  const inDeg = new Map<string, number>();
  const outs = new Map<string, string[]>();
  for (const e of validEdges) {
    inDeg.set(e.target, (inDeg.get(e.target) ?? 0) + 1);
    const arr = outs.get(e.source);
    if (arr) arr.push(e.target);
    else outs.set(e.source, [e.target]);
  }
  for (const n of nodes) {
    if ((inDeg.get(n.id) ?? 0) > 0) continue;
    const targets = outs.get(n.id);
    if (!targets?.length) continue;
    const minTarget = Math.min(...targets.map((t) => layer.get(t) ?? 0));
    const base = layer.get(n.id) ?? 0;
    if (minTarget - 1 < base) layer.set(n.id, Math.max(0, minTarget - 1));
  }

  // Compress used layers into consecutive columns.
  const used = [...new Set(layer.values())].sort((a, b) => a - b);
  const colOf = new Map(used.map((l, i) => [l, i]));
  const column = new Map<string, number>();
  for (const n of nodes) column.set(n.id, colOf.get(layer.get(n.id) ?? 0) ?? 0);

  const adj = new Map<string, string[]>();
  const link = (a: string, b: string) => {
    const arr = adj.get(a);
    if (arr) arr.push(b);
    else adj.set(a, [b]);
  };
  for (const e of validEdges) {
    link(e.source, e.target);
    link(e.target, e.source);
  }

  const byCol = new Map<number, DependencyNode[]>();
  for (const n of nodes) {
    const c = column.get(n.id) ?? 0;
    const arr = byCol.get(c);
    if (arr) arr.push(n);
    else byCol.set(c, [n]);
  }
  const cols = [...byCol.keys()].sort((a, b) => a - b);

  const positions = new Map<string, { x: number; y: number }>();
  const centerY = new Map<string, number>();
  const cmp = (bary: Map<string, number>) => (a: DependencyNode, b: DependencyNode) => {
    const ba = bary.get(a.id) ?? Infinity;
    const bb = bary.get(b.id) ?? Infinity;
    if (ba !== bb) return ba < bb ? -1 : 1;
    const ta = typeRank(a.type);
    const tb = typeRank(b.type);
    if (ta !== tb) return ta - tb;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  };

  for (const c of cols) {
    const members = byCol.get(c) ?? [];
    const memberSet = new Set(members.map((m) => m.id));
    const bary = new Map<string, number>();
    for (const m of members) {
      const ys = (adj.get(m.id) ?? []).map((id) => centerY.get(id)).filter((y): y is number => y !== undefined);
      bary.set(m.id, ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : Infinity);
    }
    // Provisional order, then let nodes without earlier neighbours follow their same-column partner.
    members.sort(cmp(bary));
    const provisional = new Map(members.map((m, i) => [m.id, i]));
    for (const m of members) {
      if (bary.get(m.id) !== Infinity) continue;
      const partners = (adj.get(m.id) ?? []).filter((id) => memberSet.has(id) && bary.get(id) !== Infinity);
      if (partners.length) {
        const best = Math.min(...partners.map((p) => provisional.get(p) ?? 0));
        const partnerId = members[best]?.id;
        const pb = partnerId ? bary.get(partnerId) : undefined;
        if (pb !== undefined && pb !== Infinity) bary.set(m.id, pb + 0.001);
      }
    }
    members.sort(cmp(bary));

    const total = members.length * NODE_H + (members.length - 1) * GAP_Y;
    members.forEach((m, i) => {
      const y = -total / 2 + i * (NODE_H + GAP_Y);
      positions.set(m.id, { x: c * (NODE_W + GAP_X), y });
      centerY.set(m.id, y + NODE_H / 2);
    });
  }

  const route = (e: DependencyEdge): EdgeRoute => {
    const sc = column.get(e.source) ?? 0;
    const tc = column.get(e.target) ?? 0;
    return sc < tc ? 'forward' : sc > tc ? 'backward' : 'same';
  };

  return { positions, column, route };
}
