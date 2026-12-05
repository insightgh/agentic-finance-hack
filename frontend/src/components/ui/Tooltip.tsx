import type { ReactNode } from 'react';

interface TooltipProps {
  content: ReactNode;
  children: ReactNode;
  side?: 'bottom' | 'top';
  align?: 'start' | 'center' | 'end';
  className?: string;
  width?: string;
}

/** CSS-only tooltip shown on hover and keyboard focus. */
export function Tooltip({ content, children, side = 'bottom', align = 'center', className = '', width = 'w-72' }: TooltipProps) {
  const pos = side === 'bottom' ? 'top-full mt-2' : 'bottom-full mb-2';
  const al = align === 'start' ? 'left-0' : align === 'end' ? 'right-0' : 'left-1/2 -translate-x-1/2';
  return (
    <span className={`group/tt relative inline-flex ${className}`}>
      {children}
      <span
        role="tooltip"
        className={`pointer-events-none invisible absolute z-50 ${pos} ${al} ${width} rounded-md border border-line bg-panel p-3 text-left text-xs font-normal normal-case tracking-normal text-ink-muted opacity-0 shadow-pop transition-opacity duration-100 group-focus-within/tt:visible group-focus-within/tt:opacity-100 group-hover/tt:visible group-hover/tt:opacity-100`}
      >
        {content}
      </span>
    </span>
  );
}
