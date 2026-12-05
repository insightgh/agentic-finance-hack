import { useEffect, useRef, useState } from 'react';

/** Returns true for `ms` after `value` changes (ignores the first defined value). */
export function useFlash(value: unknown, ms = 1600): boolean {
  const prev = useRef<unknown>(value);
  const [on, setOn] = useState(false);

  useEffect(() => {
    const before = prev.current;
    prev.current = value;
    if (before === undefined || value === undefined || Object.is(before, value)) return;
    setOn(true);
    const t = setTimeout(() => setOn(false), ms);
    return () => clearTimeout(t);
  }, [value, ms]);

  return on;
}

/**
 * Tracks which rows changed between successive snapshots.
 * Returns a map of row id -> change token (present for ~`ms` after the row changed or appeared).
 * The first snapshot after `resetKey` changes never flashes.
 */
export function useRowFlashes<T>(
  rows: T[] | undefined,
  getId: (row: T) => string,
  getSignature: (row: T) => string,
  resetKey: string,
  ms = 2200,
): Record<string, number> {
  const prevRef = useRef<Map<string, string> | null>(null);
  const timers = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  const getIdRef = useRef(getId);
  const getSigRef = useRef(getSignature);
  getIdRef.current = getId;
  getSigRef.current = getSignature;
  const [flashes, setFlashes] = useState<Record<string, number>>({});

  useEffect(() => {
    prevRef.current = null;
    setFlashes({});
  }, [resetKey]);

  useEffect(() => {
    if (!rows) return;
    const next = new Map<string, string>();
    for (const r of rows) next.set(getIdRef.current(r), getSigRef.current(r));
    const prev = prevRef.current;
    prevRef.current = next;
    if (!prev) return;
    const changed: string[] = [];
    next.forEach((sig, id) => {
      if (prev.get(id) !== sig) changed.push(id);
    });
    if (!changed.length) return;
    const token = Date.now();
    setFlashes((f) => {
      const n = { ...f };
      for (const id of changed) n[id] = token;
      return n;
    });
    const t = setTimeout(() => {
      timers.current.delete(t);
      setFlashes((f) => {
        const n = { ...f };
        for (const id of changed) if (n[id] === token) delete n[id];
        return n;
      });
    }, ms);
    timers.current.add(t);
  }, [rows, ms]);

  useEffect(() => {
    const set = timers.current;
    return () => {
      set.forEach((t) => clearTimeout(t));
      set.clear();
    };
  }, []);

  return flashes;
}
