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
  success: { bg: 'bg-emerald-50', ring: 'ring-emerald-600/20', text: 'text-emerald-700' },
  failure: { bg: 'bg-rose-50',    ring: 'ring-rose-600/20',    text: 'text-rose-700' },
  error:   { bg: 'bg-rose-50',    ring: 'ring-rose-600/20',    text: 'text-rose-700' },
};

const OUTCOME_FALLBACK = { bg: 'bg-slate-100', ring: 'ring-slate-300', text: 'text-slate-600' };

const INCIDENT_EVENT_TYPES = ['auth_failed', 'forwarding_failed', 'validation_failed', 'assurance_blocked', 'ai_result_received'] as const;
type IncidentEventType = (typeof INCIDENT_EVENT_TYPES)[number];

const INCIDENT_LABELS: Record<IncidentEventType, string> = {
  auth_failed:        'Auth Failed',
  forwarding_failed:  'Forwarding Failed',
  validation_failed:  'Validation Failed',
  assurance_blocked:  'Assurance Blocked',
  ai_result_received: 'AI Result',
};

const CHIP_INACTIVE = 'bg-white border-slate-200 text-slate-500 hover:text-slate-700 hover:border-slate-300';
const CHIP_COLORS: Record<IncidentEventType, { active: string; inactive: string }> = {
  auth_failed:        { active: 'bg-rose-100 border-rose-300 text-rose-700',     inactive: CHIP_INACTIVE },
  forwarding_failed:  { active: 'bg-amber-100 border-amber-300 text-amber-700',  inactive: CHIP_INACTIVE },
  validation_failed:  { active: 'bg-violet-100 border-violet-300 text-violet-700', inactive: CHIP_INACTIVE },
  assurance_blocked:  { active: 'bg-orange-100 border-orange-300 text-orange-700', inactive: CHIP_INACTIVE },
  ai_result_received: { active: 'bg-blue-100 border-blue-300 text-blue-700',     inactive: CHIP_INACTIVE },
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

export function AuditTrail() {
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
      {/* ── Filters ── */}
      <div className="enterprise-card p-4 mb-4 space-y-3">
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
              className="inline-flex items-center gap-1 rounded-full border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-500 hover:text-slate-700 hover:border-slate-300 transition-colors ml-1"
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
              className="rounded-lg bg-white border border-slate-200 px-3 py-1.5 text-[12px] text-slate-800 focus:outline-none focus:ring-2 focus:ring-violet-500/30 focus:border-violet-500"
              data-testid="filter-from-ts"
            />
          </div>
          <div className="flex items-center gap-2">
            <label className="text-[12px] text-slate-500">To</label>
            <input
              type="datetime-local"
              value={toTs}
              onChange={(e) => { setToTs(e.target.value); setOffset(0); }}
              className="rounded-lg bg-white border border-slate-200 px-3 py-1.5 text-[12px] text-slate-800 focus:outline-none focus:ring-2 focus:ring-violet-500/30 focus:border-violet-500"
              data-testid="filter-to-ts"
            />
          </div>
        </div>
      </div>

      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-[13px] text-amber-800">
          Unable to load audit events — please refresh.
        </div>
      )}

      <div className="table-wrap">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b border-slate-200 bg-slate-50">
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Event</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Alias ID</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Actor</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Outcome</th>
              <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 whitespace-nowrap">Time</th>
            </tr>
          </thead>
          <tbody>
            {isLoading && !data && (
              <tr>
                <td colSpan={5} className="px-5 py-16 text-center">
                  <div className="flex items-center justify-center text-slate-500 text-sm">
                    <Loader2 className="w-5 h-5 mr-2.5 animate-spin text-violet-600" /> Loading events...
                  </div>
                </td>
              </tr>
            )}
            {!isLoading && events.length === 0 && (
              <tr>
                <td colSpan={5} className="px-5 py-16 text-center">
                  <div className="flex flex-col items-center">
                    <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-slate-100 ring-1 ring-inset ring-slate-200 mb-4">
                      <ScrollText className="h-6 w-6 text-slate-400" />
                    </div>
                    <p className="text-sm font-medium text-slate-600">
                      {hasAnyFilter ? 'No events match the current filters' : 'No audit events recorded yet'}
                    </p>
                    <p className="text-[12px] text-slate-400 mt-1">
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
                <tr key={event.id} className="border-b border-slate-100 hover:bg-slate-50 transition-colors">
                  <td className="px-5 py-3.5 font-mono text-[12px] text-slate-700">{event.event_type}</td>
                  <td className="px-5 py-3.5 font-mono text-[12px] text-slate-500">
                    {event.alias_id ? (
                      <span title={event.alias_id} className="cursor-help">{event.alias_id.slice(0, 8) + '...'}</span>
                    ) : '—'}
                  </td>
                  <td className="px-5 py-3.5 text-[13px] text-slate-600">{event.actor ?? '—'}</td>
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
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-slate-200 bg-white text-slate-600 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
          >
            <ChevronLeft className="w-3.5 h-3.5" /> Previous
          </button>
          <button
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-slate-200 bg-white text-slate-600 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
          >
            Next <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
