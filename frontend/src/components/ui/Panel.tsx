import type { ReactNode } from 'react';

interface PanelProps {
  title: ReactNode;
  icon?: ReactNode;
  right?: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  id?: string;
}

export function Panel({ title, icon, right, subtitle, children, className = '', bodyClassName = '', id }: PanelProps) {
  return (
    <section id={id} className={`flex min-w-0 flex-col rounded-lg border border-line bg-panel ${className}`}>
      <header className="flex min-h-[44px] items-center gap-2 border-b border-line px-4 py-2">
        {icon ? <span className="text-ink-faint">{icon}</span> : null}
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[13px] font-semibold tracking-tight text-ink">{title}</h2>
          {subtitle ? <div className="truncate text-2xs text-ink-faint">{subtitle}</div> : null}
        </div>
        {right ? <div className="flex shrink-0 items-center gap-2">{right}</div> : null}
      </header>
      <div className={`min-h-0 flex-1 ${bodyClassName}`}>{children}</div>
    </section>
  );
}

export function SubCard({
  title,
  right,
  children,
  className = '',
  tone,
}: {
  title?: ReactNode;
  right?: ReactNode;
  children: ReactNode;
  className?: string;
  tone?: string;
}) {
  return (
    <div className={`min-w-0 rounded-md border ${tone ?? 'border-line'} bg-raised/60 ${className}`}>
      {title ? (
        <div className="flex items-center justify-between gap-2 border-b border-line/80 px-3 py-2">
          <div className="min-w-0 truncate text-xs font-semibold text-ink">{title}</div>
          {right ? <div className="flex shrink-0 items-center gap-1.5">{right}</div> : null}
        </div>
      ) : null}
      <div className="p-3">{children}</div>
    </div>
  );
}

export function SectionLabel({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-1.5 mt-4 flex items-center justify-between gap-2 first:mt-0">
      <h3 className="text-xs font-semibold text-ink-muted">{children}</h3>
      {right ? <div className="text-2xs text-ink-faint">{right}</div> : null}
    </div>
  );
}
