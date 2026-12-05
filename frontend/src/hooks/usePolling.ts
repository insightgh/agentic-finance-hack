import { useCallback, useEffect, useRef, useState } from 'react';
import { isAbortError } from '../api/client';

export interface PollState<T> {
  data: T | undefined;
  error: Error | null;
  /** True until the first response (success or error) for the current key arrives. */
  loading: boolean;
  /** Epoch ms of the last response whose payload differed from the previous one. */
  lastChanged: number | null;
  /** Epoch ms of the last successful response. */
  lastOk: number | null;
  /** Trigger an immediate fetch (coalesced if one is already in flight). */
  refresh: () => void;
}

interface InternalState<T> {
  data: T | undefined;
  error: Error | null;
  loading: boolean;
  lastChanged: number | null;
  lastOk: number | null;
}

/**
 * Polls `fetcher` every `intervalMs` using a setTimeout chain (never overlapping requests).
 * - `key` identifies the resource; when it changes, state is cleared and polling restarts.
 * - Pass `fetcher = null` to disable polling.
 * - Identical payloads (by JSON) do not trigger re-renders, so downstream memoisation stays stable.
 * - Shortening the interval triggers an immediate fetch.
 */
export function usePolling<T>(
  fetcher: ((signal: AbortSignal) => Promise<T>) | null,
  intervalMs: number,
  key: string,
): PollState<T> {
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const intervalRef = useRef(intervalMs);
  const enabled = fetcher !== null;

  const [state, setState] = useState<InternalState<T>>({
    data: undefined,
    error: null,
    loading: enabled,
    lastChanged: null,
    lastOk: null,
  });
  const triggerRef = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (!enabled) {
      setState({ data: undefined, error: null, loading: false, lastChanged: null, lastOk: null });
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    let inFlight = false;
    let pending = false;
    let lastJson: string | null = null;

    setState({ data: undefined, error: null, loading: true, lastChanged: null, lastOk: null });

    const run = async (): Promise<void> => {
      if (cancelled) return;
      if (inFlight) {
        pending = true;
        return;
      }
      if (timer) clearTimeout(timer);
      const f = fetcherRef.current;
      if (!f) return;
      inFlight = true;
      controller = new AbortController();
      try {
        const data = await f(controller.signal);
        if (cancelled) return;
        const json = JSON.stringify(data ?? null);
        const now = Date.now();
        if (json !== lastJson) {
          lastJson = json;
          setState({ data, error: null, loading: false, lastChanged: now, lastOk: now });
        } else {
          setState((s) => (s.error || s.loading ? { ...s, error: null, loading: false, lastOk: now } : s));
        }
      } catch (err) {
        if (cancelled || isAbortError(err)) return;
        const e = err instanceof Error ? err : new Error(String(err));
        setState((s) => (s.error && s.error.message === e.message && !s.loading ? s : { ...s, error: e, loading: false }));
      } finally {
        inFlight = false;
        if (!cancelled) {
          if (pending) {
            pending = false;
            timer = setTimeout(() => void run(), 0);
          } else {
            timer = setTimeout(() => void run(), intervalRef.current);
          }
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
  }, [key, enabled]);

  // When the cadence speeds up, fetch now rather than waiting out the old (longer) timer.
  useEffect(() => {
    const prev = intervalRef.current;
    intervalRef.current = intervalMs;
    if (intervalMs < prev) triggerRef.current();
  }, [intervalMs]);

  const refresh = useCallback(() => triggerRef.current(), []);

  return { ...state, refresh };
}
