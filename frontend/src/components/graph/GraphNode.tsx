import { Handle, Position, type Node, type NodeProps } from '@xyflow/react';
import { memo } from 'react';
import type { DependencyNode } from '../../types/api';
import { nodeTone } from '../../lib/status';
import { nodeTypeIcon, nodeTypeLabel } from './nodeMeta';
import { NODE_H, NODE_W } from './layout';

export type GraphNodeData = {
  node: DependencyNode;
  selected: boolean;
  dimmed: boolean;
  isRoot: boolean;
};

export type RewindFlowNode = Node<GraphNodeData, 'rewind'>;

const HANDLE_CLS = '!h-1.5 !w-1.5 !min-h-0 !min-w-0 !border-0 !bg-transparent';

/** 3px left status bar, using semantic colours. */
const STATUS_BAR: Record<string, string> = {
  red: 'bg-negative-500',
  amber: 'bg-warning-500',
  green: 'bg-positive-600',
  blue: 'bg-info-500',
  slate: 'bg-linestrong',
  gray: 'bg-neutral-100',
};

const STATUS_TEXT: Record<string, string> = {
  red: 'text-negative-600',
  amber: 'text-warning-600',
  green: 'text-positive-600',
  blue: 'text-info-600',
  slate: 'text-ink-faint',
  gray: 'text-ink-dim',
};

function GraphNodeImpl({ data }: NodeProps<RewindFlowNode>) {
  const { node, selected, dimmed, isRoot } = data;
  const tone = nodeTone(node.status);
  const invalidated = node.status === 'invalidated';
  return (
    <div
      style={{ width: NODE_W, height: NODE_H }}
      className={`group relative flex cursor-pointer items-center gap-2 overflow-hidden rounded-md border bg-panel pl-3 pr-2 shadow-panel transition-[opacity,box-shadow] duration-200 ${
        invalidated ? 'border-dashed border-negative-500' : 'border-line'
      } ${selected ? 'ring-2 ring-brand-500 ring-offset-1 ring-offset-raised' : 'hover:border-linestrong'} ${dimmed ? 'opacity-30' : 'opacity-100'}`}
    >
      <span aria-hidden className={`absolute inset-y-0 left-0 w-[3px] ${STATUS_BAR[tone]}`} />
      <Handle type="target" position={Position.Left} id="l-t" className={HANDLE_CLS} isConnectable={false} />
      <Handle type="source" position={Position.Right} id="r-s" className={HANDLE_CLS} isConnectable={false} />
      <Handle type="source" position={Position.Left} id="l-s" className={HANDLE_CLS} isConnectable={false} />
      <Handle type="target" position={Position.Right} id="r-t" className={HANDLE_CLS} isConnectable={false} />
      <span className="flex shrink-0 items-center text-ink-faint">{nodeTypeIcon(node.type)}</span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-xs font-semibold leading-tight text-ink" title={node.label}>
          {node.label}
        </div>
        <div className="truncate text-2xs text-ink-muted" title={node.subtitle || node.id}>
          {node.subtitle || node.id}
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5 whitespace-nowrap text-2xs">
          <span className={`font-medium ${STATUS_TEXT[tone]}`}>{node.status}</span>
          <span className="truncate text-ink-dim">{nodeTypeLabel(node.type)}</span>
          {isRoot ? (
            <span className="ml-auto shrink-0 rounded bg-negative-50 px-1 font-medium text-negative-700 ring-1 ring-inset ring-negative-100">
              Root cause
            </span>
          ) : null}
        </div>
      </div>
    </div>
  );
}

export const GraphNode = memo(GraphNodeImpl);
