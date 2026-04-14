'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import {
  ChevronLeft,
  ChevronRight,
  ScrollText,
  Loader2,
  AlertTriangle,
  Shield,
  Search,
  Info,
} from 'lucide-react';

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

const OUTCOME_STYLE: Record<string, { bg: string; ring: string; text: string; label: string }> = {
  success: { bg: 'bg-emerald-500/[0.08]', ring: 'ring-emerald-500/20', text: 'text-emerald-300', label: 'Success' },
  failure: { bg: 'bg-rose-500/[0.08]',    ring: 'ring-rose-500/20',    text: 'text-rose-300',    label: 'Failure' },
  error:   { bg: 'bg-rose-500/[0.08]',    ring: 'ring-rose-500/20',    text: 'text-rose-300',    label: 'Error' },
};

const OUTCOME_FALLBACK = { bg: 'bg-slate-500/[0.08]', ring: 'ring-slate-500/20', text: 'text-slate-300', label: 'Unknown' };

/** Map event types to human-readable categories */
const EVENT_CATEGORY: Record<string, { label: string; color: string }> = {
  'study.received':     { label: 'Ingestion',       color: 'text-slate-400' },
  'study.anonymised':   { label: 'Anonymisation',   color: 'text-blue-400' },
  'study.delivered':    { label: 'Delivery',         color: 'text-cyan-400' },
  'study.restored':     { label: 'Restoration',      color: 'text-violet-400' },
  'auth.login':         { label: 'Authentication',   color: 'text-amber-400' },
  'auth.logout':        { label: 'Authentication',   color: 'text-amber-400' },
  'config.updated':     { label: 'Configuration',    color: 'text-indigo-400' },
};

function getEventCategory(eventType: string): { label: string; color: string } {
  if (EVENT_CATEGORY[eventType]) return EVENT_CATEGORY[eventType];
  if (eventType.startsWith('study.'))  return { label: 'Study',          color: 'text-blue-400' };
  if (eventType.startsWith('auth.'))   return { label: 'Authentication', color: 'text-amber-400' };
  if (eventType.startsWith('config.')) return { label: 'Configuration',  color: 'text-indigo-400' };
  return { label: 'System', color: 'text-slate-400' };
}

function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleDateString('en-GB', {
    day: '2-digit', month: 'short', year: 'numeric',
  }) + ' ' + d.toLocaleTimeString('en-GB', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const secs = Math.floor(diff / 1000);
  if (secs < 60) return `${secs}s ago`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

export default function AuditPage() {
  const { logout } = useAuth();
  const router = useRouter();
  const [offset, setOffset] = useState(0);

  const { data, error, isLoading } = useSWR<AuditResponse>(
    `/audit-events?limit=${PAGE_SIZE}&offset=${offset}`,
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
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

  return (
    <div>
      {/* Page Header */}
      <div className="flex items-start justify-between mb-8">
        <div>
          <h1 className="text-xl font-bold text-white">Audit Trail</h1>
          <p className="text-[13px] text-slate-500 mt-1 max-w-lg">
            Immutable, tamper-evident record of all platform operations.
            Every study lifecycle event, authentication attempt, and configuration change is logged.
          </p>
        </div>
        <div className="flex items-center gap-2 rounded-lg bg-white/[0.03] px-3 py-2 ring-1 ring-inset ring-white/[0.06]">
          <Shield className="h-3.5 w-3.5 text-emerald-400" />
          <span className="text-[11px] font-medium text-slate-400">Tamper-Proof</span>
        </div>
      </div>

      {/* Error banner */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-500/[0.08] border border-amber-500/20 px-4 py-3 text-[13px] text-amber-300 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 flex-shrink-0" />
          <div>
            <span className="font-medium">Connection Warning</span>
            <span className="text-amber-400/70 ml-1">&mdash; Unable to load audit events. Please refresh.</span>
          </div>
        </div>
      )}

      {/* Table */}
      <div className="enterprise-card overflow-hidden">
        <table className="w-full enterprise-table">
          <thead>
            <tr>
              <th style={{ width: '40px' }}>#</th>
              <th>Event Type</th>
              <th>Category</th>
              <th>Study Alias</th>
              <th>Actor</th>
              <th>Outcome</th>
              <th>Timestamp</th>
              <th style={{ width: '70px' }}>Age</th>
            </tr>
          </thead>
          <tbody>
            {isLoading && !data && (
              <tr>
                <td colSpan={8} className="!py-16 text-center">
                  <div className="flex flex-col items-center text-slate-500">
                    <Loader2 className="w-6 h-6 mb-3 animate-spin text-indigo-400" />
                    <p className="text-sm font-medium text-slate-400">Loading audit events</p>
                    <p className="text-[12px] text-slate-600 mt-0.5">Querying the immutable event ledger...</p>
                  </div>
                </td>
              </tr>
            )}
            {!isLoading && events.length === 0 && (
              <tr>
                <td colSpan={8} className="!py-16 text-center">
                  <div className="flex flex-col items-center">
                    <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] mb-5">
                      <ScrollText className="h-7 w-7 text-slate-600" />
                    </div>
                    <p className="text-sm font-semibold text-slate-300">No Audit Events Recorded</p>
                    <p className="text-[12px] text-slate-500 mt-1.5 max-w-xs">
                      Events will appear automatically as studies are processed through the pipeline.
                    </p>
                  </div>
                </td>
              </tr>
            )}
            {events.map((event, idx) => {
              const style = OUTCOME_STYLE[event.outcome] ?? OUTCOME_FALLBACK;
              const category = getEventCategory(event.event_type);
              return (
                <tr key={event.id}>
                  <td className="text-[11px] text-slate-600 font-mono tabular-nums">
                    {offset + idx + 1}
                  </td>
                  <td>
                    <span className="font-mono text-[12px] text-slate-300">{event.event_type}</span>
                  </td>
                  <td>
                    <span className={`text-[11px] font-semibold uppercase tracking-wide ${category.color}`}>
                      {category.label}
                    </span>
                  </td>
                  <td>
                    {event.alias_id ? (
                      <span className="font-mono text-[12px] text-indigo-300/80" title={event.alias_id}>
                        {event.alias_id.slice(0, 12)}...
                      </span>
                    ) : (
                      <span className="text-[12px] text-slate-600">&mdash;</span>
                    )}
                  </td>
                  <td className="text-[13px] text-slate-400">{event.actor ?? <span className="text-slate-600">&mdash;</span>}</td>
                  <td>
                    <span className={`inline-flex items-center rounded-md px-2.5 py-0.5 text-[10px] font-semibold tracking-wide ring-1 ring-inset ${style.bg} ${style.ring} ${style.text}`}>
                      {style.label}
                    </span>
                  </td>
                  <td className="text-[12px] text-slate-500 font-mono whitespace-nowrap">
                    {formatDateTime(event.created_at)}
                  </td>
                  <td className="text-[11px] text-slate-600 whitespace-nowrap">
                    {relativeTime(event.created_at)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      <div className="flex items-center justify-between mt-4">
        <div className="text-[12px] text-slate-500">
          {events.length > 0 ? (
            <>
              Showing <span className="font-medium text-slate-400">{offset + 1}&ndash;{offset + events.length}</span> events
              <span className="text-slate-700 mx-2">&middot;</span>
              Page <span className="font-medium text-slate-400">{currentPage}</span>
            </>
          ) : (
            'No events to display'
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            disabled={!hasPrev}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-white/[0.06] bg-white/[0.03] text-slate-400 hover:bg-white/[0.06] hover:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition-all"
          >
            <ChevronLeft className="w-3.5 h-3.5" /> Previous
          </button>
          <span className="text-[11px] text-slate-600 px-2 font-mono tabular-nums">{currentPage}</span>
          <button
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-medium border border-white/[0.06] bg-white/[0.03] text-slate-400 hover:bg-white/[0.06] hover:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition-all"
          >
            Next <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Info notice */}
      <div className="flex items-start gap-2 mt-6 px-1 text-[11px] text-slate-600">
        <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
        <p>
          Audit events are stored in an append-only ledger backed by the Secure Ledger service.
          Records cannot be modified or deleted after creation.
        </p>
      </div>
    </div>
  );
}
