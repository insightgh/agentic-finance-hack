import type {
  DependencyNodeStatus,
  IncidentStatus,
  PlanVerdict,
  ProviderMode,
} from '../types/api';

export type Tone = 'red' | 'amber' | 'green' | 'blue' | 'slate' | 'gray';

export const TERMINAL_INCIDENT_STATUSES: ReadonlySet<string> = new Set([
  'RECOVERED',
  'FAILED',
  'STALE_STATE',
  'INSUFFICIENT_EVIDENCE',
  'REJECTED',
]);

export const FAILURE_INCIDENT_STATUSES: ReadonlySet<string> = new Set([
  'FAILED',
  'STALE_STATE',
  'INSUFFICIENT_EVIDENCE',
  'REJECTED',
]);

export function isTerminalIncident(status: IncidentStatus | string | null | undefined): boolean {
  return !!status && TERMINAL_INCIDENT_STATUSES.has(status);
}

export function incidentTone(status: IncidentStatus | string | null | undefined): Tone {
  switch (status) {
    case 'RECOVERED':
      return 'green';
    case 'AWAITING_APPROVAL':
    case 'MEMORY_SYNC_PENDING':
      return 'amber';
    case 'FAILED':
    case 'STALE_STATE':
    case 'INSUFFICIENT_EVIDENCE':
    case 'REJECTED':
    case 'DETECTED':
      return 'red';
    case null:
    case undefined:
      return 'gray';
    default:
      return 'blue';
  }
}

export function nodeTone(status: DependencyNodeStatus | string | null | undefined): Tone {
  switch (status) {
    case 'affected':
    case 'invalidated':
      return 'red';
    case 'pending':
      return 'amber';
    case 'repaired':
      return 'green';
    case 'evidence':
      return 'blue';
    default:
      return 'slate';
  }
}

export function verdictTone(v: PlanVerdict | string | null | undefined): Tone {
  switch (v) {
    case 'PASS':
      return 'green';
    case 'FAIL':
      return 'red';
    case 'REVIEW':
      return 'amber';
    default:
      return 'gray';
  }
}

export function modeTone(mode: ProviderMode | string | null | undefined): Tone {
  switch (mode) {
    case 'LIVE':
      return 'green';
    case 'LOCAL':
      return 'amber';
    case 'ERROR':
      return 'red';
    default:
      return 'gray';
  }
}

export function invoiceStatusTone(status: string): Tone {
  switch (status) {
    case 'PAID':
      return 'green';
    case 'OVERDUE':
      return 'red';
    case 'PARTIALLY_PAID':
      return 'amber';
    default:
      return 'slate';
  }
}

export function paymentStatusTone(status: string): Tone {
  switch (status) {
    case 'APPLIED':
      return 'green';
    case 'PARTIALLY_APPLIED':
      return 'amber';
    case 'UNAPPLIED':
      return 'amber';
    default:
      return 'slate';
  }
}

export function levelTone(level: string): Tone {
  switch (level) {
    case 'success':
      return 'green';
    case 'warning':
      return 'amber';
    case 'error':
      return 'red';
    default:
      return 'blue';
  }
}

export function syncTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'SYNCED':
    case 'DONE':
      return 'green';
    case 'PENDING':
    case 'SYNCED_PARTIAL':
      return 'amber';
    case 'FAILED':
      return 'red';
    default:
      return 'gray';
  }
}

export function memoryStatusTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'ACTIVE':
      return 'green';
    case 'UNVERIFIED':
      return 'amber';
    case 'SUPERSEDED':
    case 'INVALID':
      return 'red';
    default:
      return 'gray';
  }
}

/**
 * Tailwind class fragments per tone, mapped onto the semantic light scales
 * (negative / warning / positive / info / neutral). Kept as full literal strings
 * so Tailwind can see them. Tone names are unchanged for API stability.
 */
export const TONE: Record<
  Tone,
  { text: string; textStrong: string; bg: string; border: string; ring: string; dot: string; chip: string; stroke: string }
> = {
  red: {
    text: 'text-negative-600',
    textStrong: 'text-negative-700',
    bg: 'bg-negative-50',
    border: 'border-negative-100',
    ring: 'ring-negative-100',
    dot: 'bg-negative-500',
    chip: 'bg-negative-50 text-negative-700 ring-1 ring-inset ring-negative-100',
    stroke: '#D63A2F',
  },
  amber: {
    text: 'text-warning-600',
    textStrong: 'text-warning-700',
    bg: 'bg-warning-50',
    border: 'border-warning-100',
    ring: 'ring-warning-100',
    dot: 'bg-warning-500',
    chip: 'bg-warning-50 text-warning-700 ring-1 ring-inset ring-warning-100',
    stroke: '#DC7C12',
  },
  green: {
    text: 'text-positive-600',
    textStrong: 'text-positive-700',
    bg: 'bg-positive-50',
    border: 'border-positive-100',
    ring: 'ring-positive-100',
    dot: 'bg-positive-500',
    chip: 'bg-positive-50 text-positive-700 ring-1 ring-inset ring-positive-100',
    stroke: '#1E9A69',
  },
  blue: {
    text: 'text-info-600',
    textStrong: 'text-info-700',
    bg: 'bg-info-50',
    border: 'border-info-100',
    ring: 'ring-info-100',
    dot: 'bg-info-500',
    chip: 'bg-info-50 text-info-700 ring-1 ring-inset ring-info-100',
    stroke: '#2E78E0',
  },
  slate: {
    text: 'text-neutral-600',
    textStrong: 'text-neutral-700',
    bg: 'bg-neutral-50',
    border: 'border-neutral-100',
    ring: 'ring-neutral-100',
    dot: 'bg-neutral-500',
    chip: 'bg-neutral-50 text-neutral-700 ring-1 ring-inset ring-neutral-100',
    stroke: '#7A8597',
  },
  gray: {
    text: 'text-ink-faint',
    textStrong: 'text-ink-muted',
    bg: 'bg-neutral-50',
    border: 'border-line',
    ring: 'ring-line',
    dot: 'bg-ink-dim',
    chip: 'bg-neutral-50 text-ink-faint ring-1 ring-inset ring-line',
    stroke: '#98A2B3',
  },
};

export function flashClass(tone: Tone | null | undefined): string {
  switch (tone) {
    case 'green':
      return 'animate-flash-green';
    case 'red':
      return 'animate-flash-red';
    case null:
    case undefined:
      return '';
    default:
      return 'animate-flash-blue';
  }
}
