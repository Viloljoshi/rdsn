'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import {
  Loader2,
  FileText,
  Activity,
  CheckCircle2,
  Clock,
  AlertTriangle,
  Search,
  RefreshCw,
} from 'lucide-react';
import Link from 'next/link';
import { useState, useMemo } from 'react';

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
const IN_PROGRESS_STATUSES = new Set(['received', 'anonymising', 'restoring']);
const COMPLETED_STATUSES = new Set(['anonymised', 'delivered', 'restored']);

function formatDateTime(iso: string | null): string {
  if (!iso) return '\u2014';
  const d = new Date(iso);
  return d.toLocaleDateString('en-GB', {
    day: '2-digit', month: 'short', year: 'numeric',
  }) + ' ' + d.toLocaleTimeString('en-GB', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

function relativeTime(iso: string | null): string {
  if (!iso) return '';
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

export default function StudiesPage() {
  const { logout } = useAuth();
  const router = useRouter();
  const [searchQuery, setSearchQuery] = useState('');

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

  const filteredStudies = useMemo(() => {
    if (!searchQuery.trim()) return studies;
    const q = searchQuery.toLowerCase();
    return studies.filter(
      (s) =>
        (s.alias_id?.toLowerCase().includes(q) ?? false) ||
        s.status.toLowerCase().includes(q),
    );
  }, [studies, searchQuery]);

  const allTerminal =
    !!studies.length &&
    studies.every((s) => TERMINAL_STATUSES.has(s.status));

  // KPI calculations
  const totalStudies = studies.length;
  const inProgress = studies.filter((s) => IN_PROGRESS_STATUSES.has(s.status)).length;
  const completed = studies.filter((s) => COMPLETED_STATUSES.has(s.status)).length;
  const completionRate = totalStudies > 0 ? Math.round((completed / totalStudies) * 100) : 0;

  const KPI_CARDS = [
    {
      label: 'Total Studies',
      value: totalStudies,
      sublabel: 'In pipeline',
      icon: FileText,
      color: 'text-slate-300',
      iconBg: 'bg-slate-500/10 ring-slate-500/20',
      iconColor: 'text-slate-400',
    },
    {
      label: 'In Progress',
      value: inProgress,
      sublabel: 'Active processing',
      icon: Activity,
      color: 'text-blue-300',
      iconBg: 'bg-blue-500/10 ring-blue-500/20',
      iconColor: 'text-blue-400',
    },
    {
      label: 'Completed',
      value: completed,
      sublabel: `${completionRate}% completion rate`,
      icon: CheckCircle2,
      color: 'text-emerald-300',
      iconBg: 'bg-emerald-500/10 ring-emerald-500/20',
      iconColor: 'text-emerald-400',
    },
    {
      label: 'Avg. Processing',
      value: '\u2014',
      sublabel: 'End-to-end time',
      icon: Clock,
      color: 'text-amber-300',
      iconBg: 'bg-amber-500/10 ring-amber-500/20',
      iconColor: 'text-amber-400',
    },
  ];

  return (
    <div>
      {/* Page Header */}
      <div className="flex items-start justify-between mb-8">
        <div>
          <h1 className="text-xl font-bold text-white">Study Management</h1>
          <p className="text-[13px] text-slate-500 mt-1 max-w-lg">
            Monitor and manage DICOM studies through the anonymisation pipeline.
            Studies are automatically processed upon receipt from connected PACS nodes.
          </p>
        </div>
        <button
          onClick={() => mutate()}
          className="inline-flex items-center gap-2 rounded-lg bg-white/[0.04] px-3.5 py-2 text-[12px] font-medium text-slate-400 ring-1 ring-inset ring-white/[0.06] hover:bg-white/[0.06] hover:text-slate-200 transition-all"
          title="Refresh study data"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-4 gap-4 mb-8">
        {KPI_CARDS.map(({ label, value, sublabel, icon: Icon, color, iconBg, iconColor }) => (
          <div
            key={label}
            className="enterprise-card p-5"
          >
            <div className="flex items-start justify-between mb-3">
              <div className={`flex h-9 w-9 items-center justify-center rounded-lg ring-1 ring-inset ${iconBg}`}>
                <Icon className={`h-4 w-4 ${iconColor}`} />
              </div>
            </div>
            <p className={`text-2xl font-bold tracking-tight ${color}`}>{value}</p>
            <p className="text-[12px] font-medium text-slate-400 mt-0.5">{label}</p>
            <p className="text-[10px] text-slate-600 mt-0.5">{sublabel}</p>
          </div>
        ))}
      </div>

      {/* Alerts */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-500/[0.08] border border-amber-500/20 px-4 py-3 text-[13px] text-amber-300 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 flex-shrink-0" />
          <div>
            <span className="font-medium">Connection Warning</span>
            <span className="text-amber-400/70 ml-1">&mdash; Unable to refresh study data. Retrying automatically.</span>
          </div>
        </div>
      )}

      {allTerminal && (
        <div className="mb-4 rounded-xl bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-3 text-[13px] text-emerald-300 flex items-center gap-2.5">
          <CheckCircle2 className="h-4 w-4 flex-shrink-0" />
          <div>
            <span className="font-medium">Pipeline Complete</span>
            <span className="text-emerald-400/70 ml-1">&mdash; All studies have been restored successfully.</span>
          </div>
        </div>
      )}

      {/* Loading state */}
      {isLoading && !data && (
        <div className="flex flex-col items-center justify-center py-20 text-slate-500 text-sm">
          <Loader2 className="w-6 h-6 mb-3 animate-spin text-indigo-400" />
          <p className="text-sm font-medium text-slate-400">Loading studies</p>
          <p className="text-[12px] text-slate-600 mt-0.5">Fetching pipeline data from gateway...</p>
        </div>
      )}

      {/* Error state */}
      {error && !data && (
        <div className="rounded-xl bg-rose-500/[0.08] border border-rose-500/20 px-6 py-5 text-center">
          <AlertTriangle className="h-6 w-6 text-rose-400 mx-auto mb-2" />
          <p className="text-sm font-medium text-rose-300">Unable to Load Studies</p>
          <p className="text-[12px] text-rose-400/70 mt-1">Check your connection and ensure the gateway is running.</p>
        </div>
      )}

      {/* Empty state */}
      {data && studies.length === 0 && (
        <div className="flex flex-col items-center justify-center py-20 text-center">
          <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] mb-5">
            <FileText className="h-7 w-7 text-slate-600" />
          </div>
          <p className="text-sm font-semibold text-slate-300">No Studies in Pipeline</p>
          <p className="text-[12px] text-slate-500 mt-1.5 max-w-xs">
            Send a DICOM file via a connected PACS node or the PACS Simulator to begin processing.
          </p>
        </div>
      )}

      {/* Studies Table */}
      {filteredStudies.length > 0 && (
        <div>
          {/* Search & Filter Bar */}
          <div className="flex items-center justify-between mb-4">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-600" />
              <input
                type="text"
                placeholder="Search by Alias ID or status..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-72 rounded-lg bg-white/[0.03] border border-white/[0.06] pl-9 pr-4 py-2 text-[12px] text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-500/20 transition-all"
              />
            </div>
            <div className="flex items-center gap-3 text-[11px] text-slate-600">
              <span>{filteredStudies.length} of {studies.length} studies</span>
              <span className="text-slate-700">&middot;</span>
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
                Auto-refresh: 5s
              </span>
            </div>
          </div>

          {/* Table */}
          <div className="enterprise-card overflow-hidden">
            <table className="w-full enterprise-table">
              <thead>
                <tr>
                  <th style={{ width: '40px' }}>#</th>
                  <th>Study Alias ID</th>
                  <th>Pipeline Status</th>
                  <th>Received</th>
                  <th>Last Updated</th>
                  <th style={{ width: '80px' }}>Age</th>
                </tr>
              </thead>
              <tbody>
                {filteredStudies.map((study, idx) => (
                  <tr
                    key={study.alias_id ?? idx}
                    className={study.alias_id ? 'cursor-pointer' : ''}
                    onClick={() => study.alias_id && router.push(`/studies/${study.alias_id}`)}
                  >
                    <td className="text-[11px] text-slate-600 font-mono tabular-nums">
                      {idx + 1}
                    </td>
                    <td>
                      {study.alias_id ? (
                        <Link
                          href={`/studies/${study.alias_id}`}
                          className="font-mono text-[12px] text-indigo-300 hover:text-indigo-200 transition-colors"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {study.alias_id.substring(0, 16)}...
                        </Link>
                      ) : (
                        <span className="font-mono text-[12px] text-slate-600">Pending...</span>
                      )}
                    </td>
                    <td>
                      <StatusBadge status={study.status} showSpinner />
                    </td>
                    <td className="text-[12px] text-slate-500 font-mono">
                      {formatDateTime(study.created_at)}
                    </td>
                    <td className="text-[12px] text-slate-500 font-mono">
                      {formatDateTime(study.updated_at)}
                    </td>
                    <td className="text-[11px] text-slate-600">
                      {relativeTime(study.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* No search results */}
      {studies.length > 0 && filteredStudies.length === 0 && searchQuery && (
        <div className="text-center py-12">
          <Search className="h-6 w-6 text-slate-600 mx-auto mb-2" />
          <p className="text-sm text-slate-400">No studies match &ldquo;{searchQuery}&rdquo;</p>
          <button
            onClick={() => setSearchQuery('')}
            className="text-[12px] text-indigo-400 hover:text-indigo-300 mt-1 transition-colors"
          >
            Clear search
          </button>
        </div>
      )}
    </div>
  );
}
