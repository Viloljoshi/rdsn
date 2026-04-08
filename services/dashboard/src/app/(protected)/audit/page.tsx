'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { ChevronLeft, ChevronRight } from 'lucide-react';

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

const OUTCOME_STYLE: Record<string, string> = {
  success: 'bg-green-100 text-green-700',
  failure: 'bg-red-100 text-red-700',
  error:   'bg-red-100 text-red-700',
};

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
      <h1 className="text-2xl font-bold text-gray-900 mb-6">Audit Log</h1>

      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-lg bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800">
          Unable to load audit events — please refresh.
        </div>
      )}

      <div className="bg-white rounded-xl border border-gray-200 overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 border-b border-gray-200">
            <tr>
              <th className="text-left px-4 py-3 font-semibold text-gray-700">Event</th>
              <th className="text-left px-4 py-3 font-semibold text-gray-700">Alias ID</th>
              <th className="text-left px-4 py-3 font-semibold text-gray-700">Actor</th>
              <th className="text-left px-4 py-3 font-semibold text-gray-700">Outcome</th>
              <th className="text-left px-4 py-3 font-semibold text-gray-700">Time</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {isLoading && !data && (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-gray-400">Loading…</td>
              </tr>
            )}
            {!isLoading && events.length === 0 && (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-gray-400">No audit events recorded yet.</td>
              </tr>
            )}
            {events.map((event) => (
              <tr key={event.id} className="hover:bg-gray-50 transition-colors">
                <td className="px-4 py-3 font-mono text-xs text-gray-700">{event.event_type}</td>
                <td className="px-4 py-3 font-mono text-xs text-gray-500">
                  {event.alias_id ? event.alias_id.slice(0, 8) + '…' : '—'}
                </td>
                <td className="px-4 py-3 text-gray-600">{event.actor ?? '—'}</td>
                <td className="px-4 py-3">
                  <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${OUTCOME_STYLE[event.outcome] ?? 'bg-gray-100 text-gray-700'}`}>
                    {event.outcome}
                  </span>
                </td>
                <td className="px-4 py-3 text-gray-500 whitespace-nowrap">
                  {new Date(event.created_at).toLocaleString()}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      <div className="flex items-center justify-between mt-4 text-sm text-gray-500">
        <span>Showing {offset + 1}–{offset + events.length}</span>
        <div className="flex gap-2">
          <button
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            disabled={!hasPrev}
            className="inline-flex items-center gap-1 rounded px-3 py-1 border border-gray-200 disabled:opacity-40 hover:bg-gray-50 transition-colors"
          >
            <ChevronLeft className="w-4 h-4" /> Previous
          </button>
          <button
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext}
            className="inline-flex items-center gap-1 rounded px-3 py-1 border border-gray-200 disabled:opacity-40 hover:bg-gray-50 transition-colors"
          >
            Next <ChevronRight className="w-4 h-4" />
          </button>
        </div>
      </div>
    </div>
  );
}
