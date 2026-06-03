'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { ChevronLeft, ChevronRight, ScrollText, Loader2, X } from 'lucide-react';

interface AuditEvent {
  id: number;
  event_type: string;
  org_id: string;
  alias_id: string | null;
  actor: string | null;
  outcome: string;
  created_at: string;
  metadata: Record<string, unknown> | null;
}

interface AuditResponse {
  events: AuditEvent[];
  limit: number;
  offset: number;
}

const PAGE_SIZE = 20;

const OUTCOME_STYLE: Record<string, { bg: string; ring: string; text: string }> = {
  success: { bg: 'bg-emerald-500/[0.08]', ring: 'ring-emerald-500/20', text: 'text-emerald-300' },
  failure: { bg: 'bg-rose-500/[0.08]',    ring: 'ring-rose-500/20',    text: 'text-rose-300' },
  error:   { bg: 'bg-rose-500/[0.08]',    ring: 'ring-rose-500/20',    text: 'text-rose-300' },
};

const OUTCOME_FALLBACK = { bg: 'bg-slate-500/[0.08]', ring: 'ring-slate-500/20', text: 'text-slate-300' };

const INCIDENT_EVENT_TYPES = ['auth_failed', 'forwarding_failed', 'validation_failed', 'assurance_blocked', 'ai_result_received'] as const;
type IncidentEventType = (typeof INCIDENT_EVENT_TYPES)[number];

const INCIDENT_LABELS: Record<IncidentEventType, string> = {
  auth_failed:        'Auth Failed',
  forwarding_failed:  'Forwarding Failed',
  validation_failed:  'Validation Failed',
  assurance_blocked:  'Assurance Blocked',
  ai_result_received: 'AI Result',
};

const CHIP_COLORS: Record<IncidentEventType, { active: string; inactive: string }> = {
  auth_failed:        { active: 'bg-rose-500/20 border-rose-500/40 text-rose-300',    inactive: 'bg-transparent border-white/[0.08] text-slate-500 hover:text-slate-300 hover:border-white/[0.16]' },
  forwarding_failed:  { active: 'bg-amber-500/20 border-amber-500/40 text-amber-300', inactive: 'bg-transparent border-white/[0.08] text-slate-500 hover:text-slate-300 hover:border-white/[0.16]' },
  validation_failed:  { active: 'bg-violet-500/20 border-violet-500/40 text-violet-300', inactive: 'bg-transparent border-white/[0.08] text-slate-500 hover:text-slate-300 hover:border-white/[0.16]' },
  assurance_blocked:  { active: 'bg-orange-500/20 border-orange-500/40 text-orange-300', inactive: 'bg-transparent border-white/[0.08] text-slate-500 hover:text-slate-300 hover:border-white/[0.16]' },
  ai_result_received: { active: 'bg-blue-500/20 border-blue-500/40 text-blue-300',    inactive: 'bg-transparent border-white/[0.08] text-slate-500 hover:text-slate-300 hover:border-white/[0.16]' },
};

function buildQueryString(
  offset: number,
  activeFilters: Set<IncidentEventType>,
  fromTs: string,
  toTs: string,
): string {
  if (activeFilters.size === 0 && !fromTs && !toTs) {
    return `/audit-events?limit=${PAGE_SIZE}&offset=${offset}`;
  }

  // When any incident filter is active, use the incidents endpoint
  const base = activeFilters.size > 0
    ? `/audit-events/incidents`
    : `/audit-events`;

  const params = new URLSearchParams();
  params.set('limit', String(PAGE_SIZE));
  params.set('offset', String(offset));
  if (activeFilters.size > 0) {
    [...activeFilters].forEach((t) => params.append('event_types', t));
  }
  if (fromTs) params.set('from_ts', new Date(fromTs).toISOString());
  if (toTs)   params.set('to_ts',   new Date(toTs).toISOString());
  return `${base}?${params.toString()}`;
}

export function AuditContent() {
  const { logout } = useAuth();
  const router = useRouter();
  const [offset, setOffset] = useState(0);
  const [activeFilters, setActiveFilters] = useState<Set<IncidentEventType>>(new Set());
  const [fromTs, setFromTs] = useState('');
  const [toTs, setToTs] = useState('');

  const queryKey = buildQueryString(offset, activeFilters, fromTs, toTs);

  const { data, error, isLoading } = useSWR<AuditResponse>(
    queryKey,
    fetcher,
    {
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const events = data?.events ?? [];
  const hasPrev = offset > 0;
  const hasNext = events.length === PAGE_SIZE;

  function toggleFilter(type: IncidentEventType) {
    setOffset(0);
    setActiveFilters((prev) => {
      const next = new Set(prev);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  }

  function clearFilters() {
    setActiveFilters(new Set());
    setFromTs('');
    setToTs('');
    setOffset(0);
  }

  const hasAnyFilter = activeFilters.size > 0 || fromTs || toTs;

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-white">Audit Log</h1>
          <p className="text-[13px] text-slate-500 mt-0.5">Immutable record of all platform events</p>
        </div>
      </div>

      {/* ── Filters ── */}
      <div className="mb-5 space-y-3">
        {/* Incident type chips */}
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mr-1">Filter:</span>
          {INCIDENT_EVENT_TYPES.map((type) => {
            const isActive = activeFilters.has(type);
            const colors = CHIP_COLORS[type];
            return (
              <button
                key={type}
                onClick={() => toggleFilter(type)}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-semibold transition-all ${
                  isActive ? colors.active : colors.inactive
                }`}
                data-testid={`filter-chip-${type}`}
                aria-pressed={isActive}
              >
                {INCIDENT_LABELS[type]}
              </button>
            );
          })}

          {hasAnyFilter && (
            <button
              onClick={clearFilters}
              className="inline-flex items-center gap-1 rounded-full border border-white/[0.08] px-2.5 py-1 text-[11px] font-medium text-slate-500 hover:text-slate-300 hover:border-white/[0.16] transition-colors ml-1"
              data-testid="clear-filters"
            >
              <X className="h-3 w-3" />
              Clear
            </button>
          )}
        </div>

        {/* Time range pickers */}
        <div className="flex items-center gap-3 flex-wrap">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Time range:</span>
          <div className="flex items-center gap-2">
            <label className="text-[12px] text-slate-500">From</label>
            <input
              type="datetime-local"
              value={fromTs}
              onChange={(e) => { setFromTs(e.target.value); setOffset(0); }}
              className="rounded-lg bg-white/[0.04] border border-white/[0.08] px-3 py-1.5 text-[12px] text-white focus:outline-none focus:ring-1 focus:ring-indigo-500/60 [color-scheme:dark]"
              data-testid="filter-from-ts"
            />
          </div>
          <div className="flex items-center gap-2">
            <label className="text-[12px] text-slate-500">To</label>
            <input
              type="datetime-local"
              value={toTs}
              onChange={(e) => { setToTs(e.target.value); setOffset(0); }}
              className="rounded-lg bg-white/[0.04] border border-white/[0.08] px-3 py-1.5 text-[12px] text-white focus:outline-none focus:ring-1 focus:ring-indigo-500/60 [color-scheme:dark]"
              data-testid="filter-to-ts"
            />
          </div>
        </div>
      </div>

      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-500/[0.08] border border-amber-500/20 px-4 py-3 text-[13px] text-amber-300">
          Unable to load audit events — please refresh.
        </div>
      )}

      <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] backdrop-blur-sm overflow-hidden">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b border-white/[0.06]">
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Event</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Alias ID</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Actor</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Outcome</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Time</th>
            </tr>
          </thead>
          <tbody>
            {isLoading && !data && (
              <tr>
                <td colSpan={5} className="px-5 py-16 text-center">
                  <div className="flex items-center justify-center text-slate-500 text-sm">
                    <Loader2 className="w-5 h-5 mr-2.5 animate-spin text-indigo-400" /> Loading events...
                  </div>
                </td>
              </tr>
            )}
            {!isLoading && events.length === 0 && (
              <tr>
                <td colSpan={5} className="px-5 py-16 text-center">
                  <div className="flex flex-col items-center">
                    <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] mb-4">
                      <ScrollText className="h-6 w-6 text-slate-600" />
                    </div>
                    <p className="text-sm font-medium text-slate-400">
                      {hasAnyFilter ? 'No events match the current filters' : 'No audit events recorded yet'}
                    </p>
                    <p className="text-[12px] text-slate-600 mt-1">
                      {hasAnyFilter
                        ? 'Try adjusting or clearing the filters above.'
                        : 'Events will appear as studies are processed through the pipeline.'}
                    </p>
                  </div>
                </td>
              </tr>
            )}
            {events.map((event) => {
              const style = OUTCOME_STYLE[event.outcome] ?? OUTCOME_FALLBACK;
              return (
                <tr key={event.id} className="border-b border-white/[0.03] hover:bg-white/[0.02] transition-colors">
                  <td className="px-5 py-3.5 font-mono text-[12px] text-slate-300">{event.event_type}</td>
                  <td className="px-5 py-3.5 font-mono text-[12px] text-slate-500">
                    {event.alias_id ? event.alias_id.slice(0, 8) + '...' : '—'}
                  </td>
                  <td className="px-5 py-3.5 text-[13px] text-slate-400">{event.actor ?? '—'}</td>
                  <td className="px-5 py-3.5">
                    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[10px] font-semibold tracking-wide ring-1 ring-inset ${style.bg} ${style.ring} ${style.text}`}>
                      {event.outcome}
                    </span>
                  </td>
                  <td className="px-5 py-3.5 text-[12px] text-slate-500 font-mono whitespace-nowrap">
                    {new Date(event.created_at).toLocaleString()}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      <div className="flex items-center justify-between mt-4 text-[13px] text-slate-500">
        <span>
          {events.length > 0
            ? `Showing ${offset + 1}–${offset + events.length}`
            : 'No events'}
        </span>
        <div className="flex gap-2">
          <button
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            disabled={!hasPrev}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-white/[0.06] bg-white/[0.03] text-slate-400 hover:bg-white/[0.06] hover:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition-all"
          >
            <ChevronLeft className="w-3.5 h-3.5" /> Previous
          </button>
          <button
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-white/[0.06] bg-white/[0.03] text-slate-400 hover:bg-white/[0.06] hover:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition-all"
          >
            Next <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
