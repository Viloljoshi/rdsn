'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { ChevronLeft, ChevronRight, ScrollText, Loader2 } from 'lucide-react';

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

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-white">Audit Log</h1>
          <p className="text-[13px] text-slate-500 mt-0.5">Immutable record of all platform events</p>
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
                    <p className="text-sm font-medium text-slate-400">No audit events recorded yet</p>
                    <p className="text-[12px] text-slate-600 mt-1">Events will appear as studies are processed through the pipeline.</p>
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
