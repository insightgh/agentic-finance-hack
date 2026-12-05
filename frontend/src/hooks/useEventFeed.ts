import { useCallback, useEffect, useRef, useState } from 'react';
import { api, isAbortError } from '../api/client';
import type { AgentEvent } from '../types/api';

const MAX_EVENTS = 500;

export interface EventFeed {
  events: AgentEvent[];
  error: Error | null;
  loading: boolean;
  refresh: () => void;
}

/**
 * Incrementally polls GET /api/events?tenant_id&after_seq. Polling is the reliable default;
 * the SSE endpoint (/api/events/stream) is proxied by Vite but not required by the UI.
 * `resetToken` changes (tenant switch, demo reset) clear the feed and restart from seq 0.
 */
export function useEventFeed(tenantId: string, intervalMs: number, resetToken: string): EventFeed {
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(true);
  const intervalRef = useRef(intervalMs);
  const triggerRef = useRef<() => void>(() => undefined);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    let inFlight = false;
    let pending = false;
    let lastSeq = 0;

    setEvents([]);
    setError(null);
    setLoading(true);

    const run = async (): Promise<void> => {
      if (cancelled) return;
      if (inFlight) {
        pending = true;
        return;
      }
      if (timer) clearTimeout(timer);
      inFlight = true;
      controller = new AbortController();
      try {
        const batch = await api.events(tenantId, lastSeq, controller.signal);
        if (cancelled) return;
        const fresh = (Array.isArray(batch) ? batch : []).filter((e) => typeof e.seq === 'number' && e.seq > lastSeq);
        if (fresh.length) {
          fresh.sort((a, b) => a.seq - b.seq);
          lastSeq = fresh[fresh.length - 1].seq;
          setEvents((prev) => {
            const seen = new Set(prev.map((e) => e.seq));
            const merged = prev.concat(fresh.filter((e) => !seen.has(e.seq)));
            return merged.length > MAX_EVENTS ? merged.slice(merged.length - MAX_EVENTS) : merged;
          });
        }
        setError((prev) => (prev ? null : prev));
        setLoading(false);
      } catch (err) {
        if (cancelled || isAbortError(err)) return;
        const e = err instanceof Error ? err : new Error(String(err));
        setError((prev) => (prev && prev.message === e.message ? prev : e));
        setLoading(false);
      } finally {
        inFlight = false;
        if (!cancelled) {
          const delay = pending ? 0 : intervalRef.current;
          pending = false;
          timer = setTimeout(() => void run(), delay);
        }
      }
    };

    triggerRef.current = () => void run();
    void run();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
      controller?.abort();
      triggerRef.current = () => undefined;
    };
  }, [tenantId, resetToken]);

  useEffect(() => {
    const prev = intervalRef.current;
    intervalRef.current = intervalMs;
    if (intervalMs < prev) triggerRef.current();
  }, [intervalMs]);

  const refresh = useCallback(() => triggerRef.current(), []);
  return { events, error, loading, refresh };
}
