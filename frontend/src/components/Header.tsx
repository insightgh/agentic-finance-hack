import { ChevronDown } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { HealthResponse, ProviderKey, ProviderMode, ProviderStatus, Tenant } from '../types/api';
import { money } from '../lib/format';

const PROVIDERS: Array<{ key: ProviderKey; label: string }> = [
  { key: 'database', label: 'Database' },
  { key: 'memory', label: 'Memory' },
  { key: 'sandbox', label: 'Sandbox' },
  { key: 'reasoning', label: 'Reasoning' },
  { key: 'market_data', label: 'Market data' },
  { key: 'decision_gate', label: 'Risk gate' },
];

const MODE_BADGE: Record<string, string> = {
  LIVE: 'bg-positive-50 text-positive-700 ring-positive-100',
  LOCAL: 'bg-warning-50 text-warning-700 ring-warning-100',
  ERROR: 'bg-negative-50 text-negative-700 ring-negative-100',
  UNCONFIGURED: 'bg-neutral-50 text-neutral-700 ring-neutral-100',
};
const UNKNOWN_BADGE = 'bg-neutral-50 text-neutral-600 ring-neutral-100';

function ModeBadge({ text }: { text: string }) {
  return (
    <span
      className={`inline-flex shrink-0 items-center rounded px-1.5 py-px font-mono text-[10.5px] font-semibold ring-1 ring-inset ${
        MODE_BADGE[text] ?? UNKNOWN_BADGE
      }`}
    >
      {text}
    </span>
  );
}

function Wordmark() {
  return (
    <div className="flex shrink-0 items-center gap-2.5">
      <div className="flex h-7 w-7 items-center justify-center rounded-md bg-brand-600">
        <svg viewBox="0 0 24 24" className="h-4 w-4 text-panel" aria-hidden>
          <path d="M11 6 4 12l7 6V6Zm9 0-7 6 7 6V6Z" fill="currentColor" />
        </svg>
      </div>
      <span className="text-[15px] font-semibold tracking-tight text-ink">Rewind</span>
    </div>
  );
}

function TenantSelector({
  tenants,
  tenantId,
  onChange,
  disabled,
}: {
  tenants: Tenant[] | undefined;
  tenantId: string;
  onChange: (id: string) => void;
  disabled?: boolean;
}) {
  if (!tenants || tenants.length === 0) {
    return (
      <div className="flex h-8 items-center rounded-md px-2 text-xs text-ink-faint">
        Tenant <span className="ml-1.5 font-mono text-ink-muted">{tenantId}</span>
      </div>
    );
  }
  return (
    <div role="radiogroup" aria-label="Tenant" className="flex rounded-md bg-sunken p-0.5">
      {tenants.map((t) => {
        const active = t.tenant_id === tenantId;
        const autonomy = t.profile === 'AUTONOMY';
        return (
          <button
            key={t.tenant_id}
            type="button"
            role="radio"
            aria-checked={active}
            disabled={disabled}
            onClick={() => onChange(t.tenant_id)}
            title={`${t.name}\nPolicy ${t.policy.policy_id ?? '—'} v${t.policy.version ?? '?'}\nApprover: ${t.policy.approver_role}\nAutonomous limit: ${money(
              t.policy.autonomous_reallocation_limit_cents,
            )}\nState v${t.state_version}`}
            className={`flex h-7 items-center gap-2 rounded px-2.5 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${
              active ? 'bg-panel text-ink shadow-panel ring-1 ring-line' : 'text-ink-muted hover:text-ink'
            }`}
          >
            <span className="max-w-[150px] truncate font-medium">{t.name.split(' ')[0]}</span>
            <span
              className={`rounded px-1 py-px text-[10px] font-semibold ring-1 ring-inset ${
                autonomy ? 'bg-info-50 text-info-700 ring-info-100' : 'bg-brand-50 text-brand-700 ring-brand-100'
              }`}
            >
              {t.profile}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function SystemsControl({
  health,
  loaded,
  stale,
}: {
  health: HealthResponse | undefined;
  loaded: boolean;
  stale: boolean;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const popId = useId();

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        btnRef.current?.focus();
      }
    };
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [open]);

  const rows = PROVIDERS.map((p) => {
    const provider: ProviderStatus | undefined = health?.providers?.[p.key];
    const modeText: string = stale ? 'UNKNOWN' : provider ? provider.mode : loaded ? 'NOT REPORTED' : '…';
    return { ...p, provider, modeText };
  });

  const count = (m: ProviderMode | 'NOT REPORTED') => rows.filter((r) => r.modeText === m).length;
  const live = count('LIVE');
  const local = count('LOCAL');
  const error = count('ERROR');
  const unconfigured = count('UNCONFIGURED');
  const missing = count('NOT REPORTED');
  const cs = health?.change_stream;

  const summaryLabel = stale
    ? 'Systems: status unknown, backend unreachable'
    : `Systems: ${live} live, ${local} local, ${error} error, ${unconfigured} unconfigured${missing ? `, ${missing} not reported` : ''}`;

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={btnRef}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        aria-label={summaryLabel}
        onClick={() => setOpen((o) => !o)}
        className={`flex h-8 items-center gap-2 rounded-md bg-panel px-2.5 text-xs text-ink ring-1 ring-line transition-colors hover:bg-raised ${
          open ? 'bg-raised' : ''
        }`}
      >
        <span className="font-medium text-ink-muted">Systems</span>
        {stale ? (
          <span className="flex items-center gap-1.5 font-medium text-negative-700">
            <span className="h-1.5 w-1.5 rounded-full bg-negative-500" />
            Unknown
          </span>
        ) : !health ? (
          <span className="text-ink-faint">{loaded ? 'Not reported' : 'Loading'}</span>
        ) : (
          <>
            <span className="flex items-center gap-1.5 font-medium tabular-nums text-ink">
              <span className={`h-1.5 w-1.5 rounded-full ${live === rows.length ? 'bg-positive-500' : 'bg-positive-600'}`} />
              {live} live
            </span>
            {local ? (
              <span className="rounded bg-warning-50 px-1.5 py-px font-medium tabular-nums text-warning-700 ring-1 ring-inset ring-warning-100">
                {local} local
              </span>
            ) : null}
            {error ? (
              <span className="rounded bg-negative-50 px-1.5 py-px font-medium tabular-nums text-negative-700 ring-1 ring-inset ring-negative-100">
                {error} error
              </span>
            ) : null}
            {unconfigured ? (
              <span className="rounded bg-neutral-50 px-1.5 py-px font-medium tabular-nums text-neutral-700 ring-1 ring-inset ring-neutral-100">
                {unconfigured} unconfigured
              </span>
            ) : null}
            {missing ? (
              <span className="rounded bg-neutral-50 px-1.5 py-px font-medium tabular-nums text-neutral-700 ring-1 ring-inset ring-neutral-100">
                {missing} not reported
              </span>
            ) : null}
          </>
        )}
        <ChevronDown className={`h-3.5 w-3.5 text-ink-faint transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open ? (
        <div
          id={popId}
          role="dialog"
          aria-label="System providers"
          className="absolute right-0 top-full z-50 mt-2 w-[420px] rounded-lg bg-panel shadow-pop ring-1 ring-line"
        >
          <div className="px-4 pb-1 pt-3 text-[13px] font-semibold text-ink">Systems</div>
          {stale ? (
            <div className="mx-4 mb-1 mt-1 rounded-md bg-negative-50 px-3 py-2 text-xs text-negative-700">
              Backend unreachable. Current provider status is unknown; last reported values are shown below.
            </div>
          ) : null}
          <ul className="divide-y divide-line">
            {rows.map((r) => (
              <li key={r.key} className="px-4 py-2.5">
                <div className="flex items-center gap-2">
                  <span className="w-24 shrink-0 text-xs font-medium text-ink">{r.label}</span>
                  <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-muted" title={r.provider?.name}>
                    {r.provider?.name ?? '—'}
                  </span>
                  {stale && r.provider ? (
                    <span className="shrink-0 text-[11px] text-ink-faint">last {r.provider.mode}</span>
                  ) : null}
                  <ModeBadge text={r.modeText} />
                </div>
                {r.provider ? (
                  <div className="mt-1 space-y-0.5 pl-[6.5rem] text-[11px] text-ink-faint">
                    {r.provider.target ? (
                      <div className="break-words">
                        <span className="text-ink-dim">Target </span>
                        <span className="text-ink-muted">{r.provider.target}</span>
                      </div>
                    ) : null}
                    {r.provider.detail ? <div className="break-words">{r.provider.detail}</div> : null}
                    {r.provider.latency_ms !== undefined && r.provider.latency_ms !== null ? (
                      <div className="tabular-nums">{r.provider.latency_ms} ms</div>
                    ) : null}
                  </div>
                ) : !stale ? (
                  <div className="mt-1 pl-[6.5rem] text-[11px] text-ink-faint">
                    {loaded ? 'The backend did not report this provider.' : 'Waiting for /api/health.'}
                  </div>
                ) : null}
              </li>
            ))}
            {cs && !stale ? (
              <li className="flex items-center gap-2 px-4 py-2.5">
                <span className="w-24 shrink-0 text-xs font-medium text-ink">Change stream</span>
                <span className="min-w-0 flex-1 truncate text-[11px] text-ink-faint" title={cs.detail ?? undefined}>
                  {cs.detail || 'MongoDB change stream'}
                </span>
                <span
                  className={`rounded px-1.5 py-px text-[10.5px] font-semibold ring-1 ring-inset ${
                    cs.active ? 'bg-positive-50 text-positive-700 ring-positive-100' : 'bg-neutral-50 text-neutral-700 ring-neutral-100'
                  }`}
                >
                  {cs.active ? 'Active' : 'Inactive'}
                </span>
              </li>
            ) : null}
          </ul>
          <div className="border-t border-line px-4 py-2 text-[11px] text-ink-faint">As reported by GET /api/health.</div>
        </div>
      ) : null}
    </div>
  );
}

export function Header({
  health,
  healthLoaded,
  healthStale,
  tenants,
  tenantId,
  onTenantChange,
  busy,
}: {
  health: HealthResponse | undefined;
  healthLoaded: boolean;
  healthStale: boolean;
  tenants: Tenant[] | undefined;
  tenantId: string;
  onTenantChange: (id: string) => void;
  busy: boolean;
}) {
  return (
    <header className="sticky top-0 z-40 border-b border-line bg-panel">
      <div className="mx-auto flex h-14 max-w-[1920px] items-center gap-5 px-6">
        <Wordmark />
        <div className="h-5 w-px bg-line" />
        <TenantSelector tenants={tenants} tenantId={tenantId} onChange={onTenantChange} disabled={busy} />
        <div className="ml-auto flex items-center gap-3">
          <SystemsControl health={health} loaded={healthLoaded} stale={healthStale} />
        </div>
      </div>
    </header>
  );
}
