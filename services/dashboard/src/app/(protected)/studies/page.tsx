'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import { RefreshCw } from 'lucide-react';
import Link from 'next/link';

interface Study {
  alias_id: string;
  status: string;
  created_at: string | null;
  updated_at: string | null;
}

interface StudiesResponse {
  studies: Study[];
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

  const allTerminal =
    !!data?.studies.length &&
    data.studies.every((s) => TERMINAL_STATUSES.has(s.status));

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-bold text-gray-900">Studies</h1>
        <button
          onClick={() => mutate()}
          className="flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-900 transition-colors"
          title="Refresh"
        >
          <RefreshCw className="w-4 h-4" />
          Refresh
        </button>
      </div>

      {/* Amber banner for non-401 errors */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-lg bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800">
          Unable to refresh study data — retrying…
        </div>
      )}

      {isLoading && !data && (
        <div className="flex items-center justify-center py-16 text-gray-400 text-sm">
          <RefreshCw className="w-4 h-4 mr-2 animate-spin" />
          Loading…
        </div>
      )}

      {data && (
        <>
          {allTerminal && (
            <div className="mb-4 rounded-lg bg-green-50 border border-green-200 px-4 py-3 text-sm text-green-800">
              All studies restored — pipeline complete.
            </div>
          )}

          <div className="bg-white rounded-xl border border-gray-200 overflow-hidden">
            <table className="w-full text-sm">
              <thead className="bg-gray-50 border-b border-gray-200">
                <tr>
                  <th className="text-left px-4 py-3 font-semibold text-gray-700">Alias ID</th>
                  <th className="text-left px-4 py-3 font-semibold text-gray-700">Status</th>
                  <th className="text-left px-4 py-3 font-semibold text-gray-700">Received</th>
                  <th className="text-left px-4 py-3 font-semibold text-gray-700">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {data.studies.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="px-4 py-8 text-center text-gray-400">
                      No studies yet. Send a DICOM file via C-STORE to get started.
                    </td>
                  </tr>
                ) : (
                  data.studies.map((study) => (
                    <tr key={study.alias_id} className="hover:bg-gray-50 transition-colors">
                      <td className="px-4 py-3 font-mono text-xs text-gray-600">
                        <Link
                          href={`/studies/${study.alias_id}`}
                          className="text-blue-600 hover:underline"
                        >
                          {study.alias_id}
                        </Link>
                      </td>
                      <td className="px-4 py-3">
                        <StatusBadge status={study.status} showSpinner />
                      </td>
                      <td className="px-4 py-3 text-gray-500">
                        {study.created_at ? new Date(study.created_at).toLocaleString() : '—'}
                      </td>
                      <td className="px-4 py-3 text-gray-500">
                        {study.updated_at ? new Date(study.updated_at).toLocaleString() : '—'}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
