import type { ReactNode } from 'react';
import { LoaderCircle } from 'lucide-react';

export function Mono({ children, className = '', title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <span title={title} className={`font-mono text-[11px] tracking-tight ${className}`}>
      {children}
    </span>
  );
}

export function Spinner({ className = 'h-3.5 w-3.5' }: { className?: string }) {
  return <LoaderCircle aria-hidden className={`animate-spin ${className}`} />;
}

export function Kv({ k, v, className = '' }: { k: ReactNode; v: ReactNode; className?: string }) {
  return (
    <div className={`flex items-baseline justify-between gap-3 py-0.5 text-xs ${className}`}>
      <span className="shrink-0 text-ink-faint">{k}</span>
      <span className="min-w-0 truncate text-right text-ink tabular-nums">{v}</span>
    </div>
  );
}

export function Stat({
  label,
  value,
  tone,
  sub,
}: {
  label: ReactNode;
  value: ReactNode;
  tone?: string;
  sub?: ReactNode;
}) {
  return (
    <div className="min-w-0 rounded-md bg-raised px-3 py-2">
      <div className="truncate text-xs text-ink-faint">{label}</div>
      <div className={`mt-0.5 truncate text-base font-semibold tabular-nums ${tone ?? 'text-ink'}`}>{value}</div>
      {sub ? <div className="mt-0.5 truncate text-2xs text-ink-faint">{sub}</div> : null}
    </div>
  );
}

export function InlineError({ error, className = '' }: { error: Error | null | undefined; className?: string }) {
  if (!error) return null;
  return (
    <div className={`rounded-md bg-negative-50 px-3 py-2 text-xs text-negative-700 ring-1 ring-inset ring-negative-100 ${className}`}>
      {error.message}
    </div>
  );
}

type BtnVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'success' | 'next';

const VARIANTS: Record<BtnVariant, string> = {
  primary: 'bg-brand-600 text-white hover:bg-brand-700 shadow-panel',
  // "next" marks the suggested next step: same filled brand action, no glow.
  next: 'bg-brand-600 text-white hover:bg-brand-700 shadow-panel',
  secondary: 'bg-panel text-ink ring-1 ring-inset ring-line hover:bg-raised',
  ghost: 'bg-transparent text-ink-muted hover:bg-raised hover:text-ink',
  danger: 'bg-panel text-negative-600 ring-1 ring-inset ring-negative-100 hover:bg-negative-50',
  success: 'bg-positive-600 text-white hover:bg-positive-700 shadow-panel',
};

export function Btn({
  children,
  onClick,
  variant = 'secondary',
  disabled,
  loading,
  className = '',
  title,
  type = 'button',
  size = 'md',
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: BtnVariant;
  disabled?: boolean;
  loading?: boolean;
  className?: string;
  title?: string;
  type?: 'button' | 'submit';
  size?: 'sm' | 'md' | 'lg';
}) {
  const sizeCls =
    size === 'lg' ? 'h-10 px-4 text-[13px]' : size === 'sm' ? 'h-7 px-2.5 text-xs' : 'h-8 px-3 text-xs';
  return (
    <button
      type={type}
      title={title}
      onClick={onClick}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={`inline-flex select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-md font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${sizeCls} ${VARIANTS[variant]} ${className}`}
    >
      {loading ? <Spinner /> : null}
      {children}
    </button>
  );
}
