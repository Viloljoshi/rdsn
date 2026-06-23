'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useMemo } from 'react';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { StudiesViewToggle } from '@/components/StudiesViewToggle';
import AssuranceGateView, { downloadGateResultsCsv, type GateResult } from '@/components/AssuranceGateView';
import { Download, RefreshCw } from 'lucide-react';

interface GateResultsResponse {
  results: GateResult[];
  page: number;
  limit: number;
}

export default function AssuranceGatePage() {
  const { logout } = useAuth();
  const router = useRouter();

  const { data, error, isLoading, mutate } = useSWR<GateResultsResponse>(
    '/cli/gate/results', fetcher,
    {
      refreshInterval: 5000,
      revalidateOnFocus: true,
      onError: (err) => { if (err?.status === 401) { logout(); router.replace('/login'); } },
    },
  );

  const results = useMemo(() => data?.results ?? [], [data]);

  return (
    <div>
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 mb-5">
        <div>
          <h1 className="page-title">Study Management</h1>
          <p className="page-subtitle max-w-xl">
            Studies re-verified by the Assurance Gate — tag-level and burnt-in pixel checks.
          </p>
        </div>
        <div className="flex items-center gap-2 self-start flex-shrink-0">
          <button
            onClick={() => downloadGateResultsCsv(results)}
            disabled={results.length === 0}
            className="btn-secondary disabled:opacity-40 disabled:cursor-not-allowed"
            title="Download the current gate results as a CSV file"
          >
            <Download className="h-3.5 w-3.5" /> Export CSV
          </button>
          <button onClick={() => mutate()} className="btn-secondary" title="Refresh data">
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>
      </div>

      <StudiesViewToggle active="gate" />

      <AssuranceGateView results={results} loaded={!!data} isLoading={isLoading} error={error} />
    </div>
  );
}
