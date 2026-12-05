import type { ReactNode } from 'react';

export function EmptyState({
  icon,
  title,
  children,
  className = '',
  compact,
}: {
  icon?: ReactNode;
  title: ReactNode;
  children?: ReactNode;
  className?: string;
  compact?: boolean;
}) {
  return (
    <div
      className={`flex flex-col items-center justify-center text-center ${compact ? 'gap-1.5 px-4 py-6' : 'gap-2 px-6 py-10'} ${className}`}
    >
      {icon ? <div className="mb-1 rounded-full border border-line bg-raised p-2.5 text-ink-faint">{icon}</div> : null}
      <div className="text-[13px] font-medium text-ink-muted">{title}</div>
      {children ? <div className="max-w-md text-xs leading-relaxed text-ink-faint">{children}</div> : null}
    </div>
  );
}

/** Inline reference to a demo-control button, e.g. <StepRef n={1}>Create financial incident</StepRef> */
export function StepRef({ n, children }: { n: number; children: ReactNode }) {
  return (
    <span className="whitespace-nowrap rounded border border-linestrong bg-raised px-1.5 py-px font-medium text-ink">
      {n} · {children}
    </span>
  );
}
