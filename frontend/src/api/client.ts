import type {
  AgentEvent,
  ApprovalDecisionResponse,
  ApproveRequest,
  CreateIncidentResponse,
  DependencyGraph,
  HealthResponse,
  Incident,
  IncidentDetail,
  LearningTestResult,
  Ledger,
  MemoryResponse,
  MemorySyncResponse,
  Metrics,
  RejectRequest,
  ResetResponse,
  SubmitEvidenceResponse,
  Tenant,
} from '../types/api';

export const API_BASE = '/api';

/** Error raised for any failed API call. `message` carries the backend `detail` when present. */
export class ApiError extends Error {
  readonly status: number;
  /** True when the backend could not be reached at all (network error or dev-proxy failure). */
  readonly unreachable: boolean;
  readonly path: string;

  constructor(message: string, opts: { status: number; unreachable: boolean; path: string }) {
    super(message);
    this.name = 'ApiError';
    this.status = opts.status;
    this.unreachable = opts.unreachable;
    this.path = opts.path;
  }
}

export function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return String(err);
}

/** Extracts a human-readable message from FastAPI-style error bodies. */
function extractDetail(body: unknown): string | null {
  if (!body || typeof body !== 'object') return null;
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map((d) => {
      if (d && typeof d === 'object') {
        const item = d as { msg?: unknown; loc?: unknown };
        const loc = Array.isArray(item.loc) ? item.loc.join('.') : '';
        const msg = typeof item.msg === 'string' ? item.msg : JSON.stringify(d);
        return loc ? `${loc}: ${msg}` : msg;
      }
      return String(d);
    });
    return parts.join('; ');
  }
  if (detail && typeof detail === 'object') {
    const msg = (detail as { message?: unknown }).message;
    if (typeof msg === 'string') return msg;
    return JSON.stringify(detail);
  }
  const message = (body as { message?: unknown }).message;
  if (typeof message === 'string') return message;
  const error = (body as { error?: unknown }).error;
  if (typeof error === 'string') return error;
  return null;
}

interface RequestOptions {
  method?: 'GET' | 'POST';
  body?: unknown;
  signal?: AbortSignal;
}

async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const url = `${API_BASE}${path}`;
  let res: Response;
  try {
    res = await fetch(url, {
      method: opts.method ?? 'GET',
      headers: {
        Accept: 'application/json',
        ...(opts.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
      cache: 'no-store',
    });
  } catch (err) {
    if (isAbortError(err)) throw err;
    throw new ApiError(`Backend unreachable at ${API_BASE}`, { status: 0, unreachable: true, path });
  }

  const text = await res.text();
  let body: unknown = undefined;
  let parsed = false;
  if (text) {
    try {
      body = JSON.parse(text);
      parsed = true;
    } catch {
      parsed = false;
    }
  }

  if (!res.ok) {
    // The Vite dev proxy answers 500 with an empty body when the backend is down;
    // gateways answer 502/503/504.
    const unreachable = [502, 503, 504].includes(res.status) || (res.status === 500 && !text);
    const detail =
      extractDetail(body) ??
      (unreachable
        ? `Backend unreachable at ${API_BASE}`
        : text && !parsed && text.length < 400
          ? text
          : `${res.status} ${res.statusText || 'error'}`);
    throw new ApiError(detail, { status: res.status, unreachable, path });
  }

  if (!text) return undefined as T;
  if (!parsed) {
    throw new ApiError(`Unexpected non-JSON response from ${url}`, { status: res.status, unreachable: false, path });
  }
  return body as T;
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : '';
}

const enc = encodeURIComponent;

export const api = {
  health: (signal?: AbortSignal) => request<HealthResponse>('/health', { signal }),
  tenants: (signal?: AbortSignal) => request<Tenant[]>('/tenants', { signal }),
  ledger: (tenantId: string, signal?: AbortSignal) => request<Ledger>(`/ledger${qs({ tenant_id: tenantId })}`, { signal }),
  dependencies: (tenantId: string, incidentId: string | null, signal?: AbortSignal) =>
    request<DependencyGraph>(`/dependencies${qs({ tenant_id: tenantId, incident_id: incidentId })}`, { signal }),
  incidents: (tenantId: string, signal?: AbortSignal) =>
    request<Incident[]>(`/incidents${qs({ tenant_id: tenantId })}`, { signal }),
  incident: (tenantId: string, incidentId: string, signal?: AbortSignal) =>
    request<IncidentDetail>(`/incidents/${enc(incidentId)}${qs({ tenant_id: tenantId })}`, { signal }),
  events: (tenantId: string, afterSeq: number, signal?: AbortSignal) =>
    request<AgentEvent[]>(`/events${qs({ tenant_id: tenantId, after_seq: afterSeq })}`, { signal }),
  memory: (tenantId: string, signal?: AbortSignal) => request<MemoryResponse>(`/memory${qs({ tenant_id: tenantId })}`, { signal }),
  metrics: (tenantId: string, signal?: AbortSignal) => request<Metrics>(`/metrics${qs({ tenant_id: tenantId })}`, { signal }),

  resetDemo: (tenantId: string) => request<ResetResponse>('/demo/reset', { method: 'POST', body: { tenant_id: tenantId } }),
  createIncident: (tenantId: string) =>
    request<CreateIncidentResponse>('/demo/create-incident', { method: 'POST', body: { tenant_id: tenantId } }),
  submitEvidence: (tenantId: string) =>
    request<SubmitEvidenceResponse>('/demo/submit-evidence', { method: 'POST', body: { tenant_id: tenantId } }),
  runLearningTest: (tenantId: string) =>
    request<LearningTestResult>('/demo/run-learning-test', { method: 'POST', body: { tenant_id: tenantId } }),
  approve: (approvalId: string, body: ApproveRequest) =>
    request<ApprovalDecisionResponse>(`/approvals/${enc(approvalId)}/approve`, { method: 'POST', body }),
  reject: (approvalId: string, body: RejectRequest) =>
    request<ApprovalDecisionResponse>(`/approvals/${enc(approvalId)}/reject`, { method: 'POST', body }),
  syncMemory: (tenantId: string) => request<MemorySyncResponse>('/memory/sync', { method: 'POST', body: { tenant_id: tenantId } }),
};
