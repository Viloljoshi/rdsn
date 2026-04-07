'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import { Loader2, FileText } from 'lucide-react';
import Link from 'next/link';

interface StudySummary {
  alias_id: string;
  status: string;
  created_at: string | null;
  updated_at: string | null;
}

interface StudiesResponse {
  studies: StudySummary[];
  page: number;
  limit: number;
}

const TERMINAL_STATUSES = new Set(['restored']);

export default function StudiesPage() {
  const { logout } = useAuth();
  const router = useRouter();

  const { data, error, isLoading, mutate } = useSWR<StudiesResponse>(
    '/studies',
    fetcher,
    {
      refreshInterval: 5000,
      revalidateOnFocus: true,
      onError: (err) => {
        if (err?.status === 401) {
          logout();
          router.replace('/login');
        }
      },
    },
  );

  const studies = data?.studies ?? [];

  const allTerminal =
    !!studies.length &&
    studies.every((s) => TERMINAL_STATUSES.has(s.status));

  void mutate; // available for manual refresh if needed

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-white">Studies</h1>
          <p className="text-[13px] text-slate-500 mt-0.5">
            {studies.length > 0 ? `${studies.length} ${studies.length === 1 ? 'study' : 'studies'} in pipeline` : 'No studies received yet'}
          </p>
        </div>
      </div>

      {/* Amber banner for non-401 errors */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-500/[0.08] border border-amber-500/20 px-4 py-3 text-[13px] text-amber-300">
          Unable to refresh study data — retrying…
        </div>
      )}

      {allTerminal && (
        <div className="mb-4 rounded-xl bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-3 text-[13px] text-emerald-300">
          All studies restored — pipeline complete.
        </div>
      )}

      {isLoading && !data && (
        <div className="flex items-center justify-center py-20 text-slate-500 text-sm">
          <Loader2 className="w-5 h-5 mr-2.5 animate-spin text-indigo-400" /> Loading studies...
        </div>
      )}

      {error && !data && (
        <div className="rounded-xl bg-rose-500/[0.08] border border-rose-500/20 px-6 py-4 text-[13px] text-rose-300">
          Unable to load studies — check your connection and try again.
        </div>
      )}

      {data && studies.length === 0 && (
        <div className="flex flex-col items-center justify-center py-20 text-center">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] mb-4">
            <FileText className="h-6 w-6 text-slate-600" />
          </div>
          <p className="text-sm font-medium text-slate-400">No studies yet</p>
          <p className="text-[12px] text-slate-600 mt-1">Send a DICOM file via the PACS Simulator to begin.</p>
        </div>
      )}

      {studies.length > 0 && (
        <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] backdrop-blur-sm overflow-hidden">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="border-b border-white/[0.06]">
                <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Alias ID</th>
                <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Status</th>
                <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Received</th>
                <th className="text-left px-5 py-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500">Updated</th>
              </tr>
            </thead>
            <tbody>
              {studies.map((study) => (
                <tr
                  key={study.alias_id}
                  className="border-b border-white/[0.03] hover:bg-white/[0.02] transition-colors cursor-pointer"
                >
                  <td className="px-5 py-3.5">
                    <Link
                      href={`/studies/${study.alias_id}`}
                      className="font-mono text-[12px] text-indigo-300 hover:text-indigo-200 transition-colors"
                    >
                      {study.alias_id.substring(0, 12)}...
                    </Link>
                  </td>
                  <td className="px-5 py-3.5">
                    <StatusBadge status={study.status} showSpinner />
                  </td>
                  <td className="px-5 py-3.5 text-[12px] text-slate-500 font-mono">
                    {study.created_at ? new Date(study.created_at).toLocaleString() : '—'}
                  </td>
                  <td className="px-5 py-3.5 text-[12px] text-slate-500 font-mono">
                    {study.updated_at ? new Date(study.updated_at).toLocaleString() : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
