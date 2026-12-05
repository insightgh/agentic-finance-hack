import { useCallback, useRef, useState } from 'react';
import { CircleCheck, CircleX, Info, X } from 'lucide-react';

export type ToastKind = 'success' | 'error' | 'info';

export interface Toast {
  id: number;
  kind: ToastKind;
  title: string;
  detail?: string;
}

export type Notify = (kind: ToastKind, title: string, detail?: string) => void;

export function useToasts(): { toasts: Toast[]; notify: Notify; dismiss: (id: number) => void } {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => {
    setToasts((t) => t.filter((x) => x.id !== id));
  }, []);

  const notify = useCallback<Notify>(
    (kind, title, detail) => {
      const id = nextId.current++;
      setToasts((t) => [...t.slice(-4), { id, kind, title, detail }]);
      setTimeout(() => dismiss(id), kind === 'error' ? 12000 : 6000);
    },
    [dismiss],
  );

  return { toasts, notify, dismiss };
}

const KIND = {
  success: { icon: CircleCheck, cls: 'border-l-positive-500', iconCls: 'text-positive-600' },
  error: { icon: CircleX, cls: 'border-l-negative-500', iconCls: 'text-negative-600' },
  info: { icon: Info, cls: 'border-l-info-500', iconCls: 'text-info-600' },
} as const;

export function ToastStack({ toasts, dismiss }: { toasts: Toast[]; dismiss: (id: number) => void }) {
  return (
    <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[380px] flex-col gap-2">
      {toasts.map((t) => {
        const k = KIND[t.kind];
        const Icon = k.icon;
        return (
          <div
            key={t.id}
            role={t.kind === 'error' ? 'alert' : 'status'}
            className={`pointer-events-auto flex animate-slide-in items-start gap-2.5 rounded-lg border border-l-[3px] border-line bg-panel p-3 shadow-pop ${k.cls}`}
          >
            <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${k.iconCls}`} aria-hidden />
            <div className="min-w-0 flex-1">
              <div className="text-[13px] font-medium text-ink">{t.title}</div>
              {t.detail ? <div className="mt-0.5 break-words text-xs text-ink-muted">{t.detail}</div> : null}
            </div>
            <button
              type="button"
              onClick={() => dismiss(t.id)}
              className="rounded p-0.5 text-ink-faint hover:bg-raised hover:text-ink"
              aria-label="Dismiss notification"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
