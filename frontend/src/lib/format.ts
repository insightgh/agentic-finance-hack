// Formatting helpers. Money is always integer cents; the only float math is the
// display-time division by 100 performed inside Intl.NumberFormat input.

const usdWhole = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 0,
  maximumFractionDigits: 0,
});
const usdCents = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const usdCompact = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  notation: 'compact',
  maximumFractionDigits: 1,
});

/** $60,000 for whole-dollar amounts, $11.00 / $60,000.50 otherwise. */
export function money(cents: number | null | undefined): string {
  if (cents === null || cents === undefined || !Number.isFinite(cents)) return '—';
  const isWhole = Math.trunc(cents) % 100 === 0;
  return (isWhole ? usdWhole : usdCents).format(cents / 100);
}

/** Always shows cents: $11.00 */
export function moneyExact(cents: number | null | undefined): string {
  if (cents === null || cents === undefined || !Number.isFinite(cents)) return '—';
  return usdCents.format(cents / 100);
}

/** $60K, $1.2M — for chart axes. */
export function moneyCompact(cents: number | null | undefined): string {
  if (cents === null || cents === undefined || !Number.isFinite(cents)) return '—';
  return usdCompact.format(cents / 100);
}

/** Signed delta: +$15,000 / −$60,000 / $0 */
export function moneyDelta(cents: number): string {
  if (cents === 0) return money(0);
  return `${cents > 0 ? '+' : '−'}${money(Math.abs(cents))}`;
}

export function shortHash(hash: string | null | undefined, n = 10): string {
  if (!hash) return '—';
  const h = hash.startsWith('sha256:') ? hash.slice(7) : hash;
  return h.length > n ? `${h.slice(0, n)}…` : h;
}

function toDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

const timeFmt = new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
const dateFmt = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
const shortDateFmt = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric' });
const dateTimeFmt = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

export function fmtTime(iso: string | null | undefined): string {
  const d = toDate(iso);
  return d ? timeFmt.format(d) : '—';
}

/** Dates like "2027-01-04" are calendar dates; format them without timezone shifting. */
export function fmtDate(iso: string | null | undefined, short = false): string {
  if (!iso) return '—';
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  const d = m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : toDate(iso);
  if (!d || Number.isNaN(d.getTime())) return iso;
  return (short ? shortDateFmt : dateFmt).format(d);
}

export function fmtDateTime(iso: string | null | undefined): string {
  const d = toDate(iso);
  return d ? dateTimeFmt.format(d) : '—';
}

export function fmtDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 2 : 1)} s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s % 60)}s`;
}

export function fmtCountdown(msLeft: number): string {
  if (msLeft <= 0) return 'expired';
  const total = Math.floor(msLeft / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export function fmtPercentBps(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return '—';
  return `${(bps / 100).toFixed(bps % 100 === 0 ? 0 : 1)}%`;
}

export function fmtRate(rate: number | null | undefined): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) return '—';
  return `${Math.round(rate * 100)}%`;
}

export function msBetween(a: string | null | undefined, b: string | null | undefined): number | null {
  const da = toDate(a);
  const db = toDate(b);
  if (!da || !db) return null;
  return db.getTime() - da.getTime();
}

/** "INVOICE_ISSUED" -> "Invoice issued" */
export function humanize(code: string | null | undefined): string {
  if (!code) return '—';
  const s = code.replace(/[_-]+/g, ' ').toLowerCase().trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function isCentsKey(key: string): boolean {
  return key.endsWith('_cents');
}

/** "pay_0123456789abcdef" -> "pay_01…cdef". Show the full value in a `title`. */
export function truncateMiddle(value: string | null | undefined, max = 18): string {
  if (!value) return '—';
  if (value.length <= max) return value;
  const keep = Math.max(2, max - 1);
  const head = Math.ceil(keep / 2);
  const tail = Math.floor(keep / 2);
  return `${value.slice(0, head)}…${value.slice(value.length - tail)}`;
}
