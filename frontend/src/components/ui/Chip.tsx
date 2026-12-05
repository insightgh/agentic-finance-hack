import type { ReactNode } from 'react';
import { TONE, type Tone } from '../../lib/status';

interface ChipProps {
  tone: Tone;
  children: ReactNode;
  dot?: boolean;
  pulse?: boolean;
  className?: string;
  title?: string;
  size?: 'xs' | 'sm';
}

export function Chip({ tone, children, dot, pulse, className = '', title, size = 'xs' }: ChipProps) {
  const t = TONE[tone];
  const sizeCls = size === 'sm' ? 'px-2 py-0.5 text-[11px]' : 'px-1.5 py-px text-[10px]';
  return (
    <span
      title={title}
      className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded font-semibold ${sizeCls} ${t.chip} ${className}`}
    >
      {dot ? (
        <span className="relative flex h-1.5 w-1.5">
          {pulse ? <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${t.dot}`} /> : null}
          <span className={`relative inline-flex h-1.5 w-1.5 rounded-full ${t.dot}`} />
        </span>
      ) : null}
      {children}
    </span>
  );
}

export function Dot({ tone, pulse, className = '' }: { tone: Tone; pulse?: boolean; className?: string }) {
  const t = TONE[tone];
  return (
    <span className={`relative inline-flex h-2 w-2 shrink-0 ${className}`}>
      {pulse ? <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${t.dot}`} /> : null}
      <span className={`relative inline-flex h-2 w-2 rounded-full ${t.dot}`} />
    </span>
  );
}
