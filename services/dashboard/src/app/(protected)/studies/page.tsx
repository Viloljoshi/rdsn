'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import { StatusBadge, statusLabel } from '@/components/StatusBadge';
import { StudiesViewToggle } from '@/components/StudiesViewToggle';
import {
  Loader2, FileText, Activity, CheckCircle2,
  AlertTriangle, Search, RefreshCw, X, Download,
} from 'lucide-react';
import Link from 'next/link';
import { useState, useMemo, useEffect } from 'react';

interface StudySummary {
  alias_id: string;
  status: string;
  created_at: string | null;
  updated_at: string | null;
  source_ae?: string | null;
  cli_name?: string | null;
}

interface StudiesResponse {
  studies: StudySummary[];
  page: number;
  limit: number;
}

// How many studies to show per page in the table.
const PAGE_SIZE = 20;

// The gateway caps each /studies request at 100. To show ALL studies (and a real
// total count) the dashboard pages through the gateway in batches and concatenates
// them, then paginates client-side — so search/filter still work across everything.
async function fetchAllStudies(): Promise<StudiesResponse> {
  const batch = 100;
  const all: StudySummary[] = [];
  for (let p = 1; p <= 200; p++) {  // hard cap: 20,000 studies
    const res = (await fetcher(`/studies?page=${p}&limit=${batch}`)) as StudiesResponse;
    const rows = res?.studies ?? [];
    all.push(...rows);
    if (rows.length < batch) break;
  }
  return { studies: all, page: 1, limit: all.length };
}

const TERMINAL_STATUSES = new Set(['restored']);
const IN_PROGRESS_STATUSES = new Set(['received', 'anonymising', 'restoring', 'forwarding', 'reidentifying', 'pending_review', 'results_received', 'ai_result_received', 'ai_result_available']);
const COMPLETED_STATUSES = new Set(['anonymised', 'delivered', 'restored', 'forwarded', 'ai_completed', 'ai_result_delivered']);
const FAILED_STATUSES = new Set(['blocked', 'forwarding_failed', 'validation_failed', 'ai_result_failed']);

// Canonical-ish ordering so status chips appear in a sensible pipeline order.
const STATUS_ORDER = [
  'received', 'anonymising', 'anonymised', 'delivered', 'restoring', 'restored',
  'pending_review', 'blocked', 'forwarding', 'forwarded', 'forwarding_failed',
  'reidentifying', 'results_received', 'ai_result_received', 'ai_result_available',
  'ai_result_delivered', 'ai_result_failed', 'ai_completed',
];

function statusRank(s: string): number {
  const i = STATUS_ORDER.indexOf(s);
  return i === -1 ? STATUS_ORDER.length : i;
}

// Parse a backend timestamp, treating timezone-naive values as UTC so everything
// renders in the *viewer's* local timezone via toLocale* (no timeZone override).
function parseTs(iso: string): Date {
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(iso);
  return new Date(hasTz ? iso : iso.replace(' ', 'T') + 'Z');
}

function formatDateTime(iso: string | null): string {
  if (!iso) return '—';
  const d = parseTs(iso);
  return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
    + ' ' + d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
}

function relativeTime(iso: string | null): string {
  if (!iso) return '';
  const diff = Date.now() - parseTs(iso).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

function csvCell(value: unknown): string {
  const s = value == null ? '' : String(value);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function downloadStudiesCsv(rows: StudySummary[]) {
  const header = ['#', 'Alias ID', 'Status', 'Received', 'Last Updated'];
  const body = rows.map((s, i) =>
    [i + 1, s.alias_id, s.status, s.created_at ?? '', s.updated_at ?? ''].map(csvCell).join(','),
  );
  const csv = [header.join(','), ...body].join('\r\n');
  const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `studies-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export default function StudiesPage() {
  const { logout } = useAuth();
  const router = useRouter();
  const [searchQuery, setSearchQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('all'); // 'all' or an exact pipeline status

  const { data, error, isLoading, mutate } = useSWR<StudiesResponse>(
    '/studies?all', fetchAllStudies,
    {
      refreshInterval: 5000,
      revalidateOnFocus: true,
      onError: (err) => { if (err?.status === 401) { logout(); router.replace('/login'); } },
    },
  );

  const studies = useMemo(() => data?.studies ?? [], [data]);

  // Count studies per pipeline status, ordered along the pipeline.
  const statusCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const s of studies) counts.set(s.status, (counts.get(s.status) ?? 0) + 1);
    return [...counts.entries()].sort((a, b) => statusRank(a[0]) - statusRank(b[0]));
  }, [studies]);

  const filteredStudies = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return studies.filter((s) => {
      if (statusFilter !== 'all' && s.status !== statusFilter) return false;
      if (!q) return true;
      return s.alias_id.toLowerCase().includes(q) || statusLabel(s.status).toLowerCase().includes(q) || s.status.toLowerCase().includes(q);
    });
  }, [studies, searchQuery, statusFilter]);

  // Client-side pagination over the filtered set.
  const [page, setPage] = useState(1);
  // Snap back to page 1 whenever the filter/search narrows the result set.
  useEffect(() => { setPage(1); }, [searchQuery, statusFilter]);
  const totalPages = Math.max(1, Math.ceil(filteredStudies.length / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pagedStudies = filteredStudies.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  const allTerminal = !!studies.length && studies.every((s) => TERMINAL_STATUSES.has(s.status));

  const totalStudies = studies.length;
  const inProgress = studies.filter((s) => IN_PROGRESS_STATUSES.has(s.status)).length;
  const completed = studies.filter((s) => COMPLETED_STATUSES.has(s.status)).length;
  const failed = studies.filter((s) => FAILED_STATUSES.has(s.status)).length;
  const completionRate = totalStudies > 0 ? Math.round((completed / totalStudies) * 100) : 0;

  const KPI_CARDS = [
    { label: 'Total Studies', value: totalStudies, sublabel: 'In pipeline', icon: FileText, accent: 'from-violet-500 to-indigo-500', iconBg: 'bg-violet-50 ring-violet-600/15', iconColor: 'text-violet-600', valueColor: 'text-slate-900' },
    { label: 'In Progress', value: inProgress, sublabel: 'Active processing', icon: Activity, accent: 'from-blue-500 to-sky-500', iconBg: 'bg-blue-50 ring-blue-600/15', iconColor: 'text-blue-600', valueColor: 'text-blue-700' },
    { label: 'Completed', value: completed, sublabel: `${completionRate}% of pipeline`, icon: CheckCircle2, accent: 'from-emerald-500 to-violet-500', iconBg: 'bg-emerald-50 ring-emerald-600/15', iconColor: 'text-emerald-600', valueColor: 'text-emerald-700' },
    { label: 'Needs Attention', value: failed, sublabel: failed > 0 ? 'Failed — review needed' : 'No failures', icon: AlertTriangle, accent: 'from-rose-500 to-orange-500', iconBg: 'bg-rose-50 ring-rose-600/15', iconColor: 'text-rose-600', valueColor: failed > 0 ? 'text-rose-700' : 'text-slate-900' },
  ];

  return (
    <div>
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 mb-5">
        <div>
          <h1 className="page-title">Study Management</h1>
          <p className="page-subtitle max-w-xl">
            Monitor DICOM studies as they move through the anonymisation pipeline.
          </p>
        </div>
        <div className="flex items-center gap-2 self-start flex-shrink-0">
          <button
            onClick={() => downloadStudiesCsv(filteredStudies)}
            disabled={filteredStudies.length === 0}
            className="btn-secondary disabled:opacity-40 disabled:cursor-not-allowed"
            title="Download the current studies as a CSV file"
          >
            <Download className="h-3.5 w-3.5" /> Export CSV
          </button>
          <button onClick={() => mutate()} className="btn-secondary" title="Refresh data">
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>
      </div>

      {/* Source toggle — pipeline (anonymised) vs Assurance Gate (re-verified) */}
      <StudiesViewToggle active="pipeline" />

      <>

      {/* KPI Cards — compact, uniform */}
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-3 mb-6 lg:mb-7">
        {KPI_CARDS.map((card) => {
          const Icon = card.icon;
          return (
            <div key={card.label} className="enterprise-card relative overflow-hidden p-3.5">
              <span className={`absolute inset-x-0 top-0 h-0.5 bg-gradient-to-r ${card.accent}`} />
              <div className="flex items-center gap-3">
                <div className={`flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg ring-1 ring-inset ${card.iconBg}`}>
                  <Icon className={`h-[17px] w-[17px] ${card.iconColor}`} />
                </div>
                <div className="min-w-0">
                  <p className={`text-2xl font-bold leading-none tracking-tight tabular-nums ${card.valueColor}`}>{card.value}</p>
                  <p className="text-[12px] font-semibold text-slate-700 mt-1 truncate">{card.label}</p>
                </div>
              </div>
              <p className="text-[10px] text-slate-400 mt-2 truncate">{card.sublabel}</p>
            </div>
          );
        })}
      </div>

      {/* Alerts */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-[13px] text-amber-800 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 flex-shrink-0 text-amber-600" />
          <div><span className="font-medium">Connection Warning</span><span className="text-amber-700/80 ml-1">&mdash; Unable to refresh study data. Retrying automatically.</span></div>
        </div>
      )}
      {allTerminal && (
        <div className="mb-4 rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-3 text-[13px] text-emerald-800 flex items-center gap-2.5">
          <CheckCircle2 className="h-4 w-4 flex-shrink-0 text-emerald-600" />
          <div><span className="font-medium">Pipeline Complete</span><span className="text-emerald-700/80 ml-1">&mdash; All studies have been restored successfully.</span></div>
        </div>
      )}

      {isLoading && !data ? (
        <div className="flex flex-col items-center justify-center py-16 text-sm enterprise-card">
          <Loader2 className="w-6 h-6 mb-3 animate-spin text-violet-600" />
          <p className="text-sm font-medium text-slate-600">Loading studies</p>
          <p className="text-[12px] text-slate-400 mt-0.5">Fetching pipeline data from gateway…</p>
        </div>
      ) : error && !data ? (
        <div className="rounded-xl bg-rose-50 border border-rose-200 px-6 py-5 text-center">
          <AlertTriangle className="h-6 w-6 text-rose-500 mx-auto mb-2" />
          <p className="text-sm font-medium text-rose-700">Unable to Load Studies</p>
          <p className="text-[12px] text-rose-600/80 mt-1">Check your connection and ensure the gateway is running.</p>
        </div>
      ) : data && studies.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 text-center enterprise-card">
          <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-slate-100 ring-1 ring-inset ring-slate-200 mb-5">
            <FileText className="h-7 w-7 text-slate-400" />
          </div>
          <p className="text-sm font-semibold text-slate-700">No Studies in Pipeline</p>
          <p className="text-[12px] text-slate-500 mt-1.5 max-w-xs">
            Send a DICOM file via a connected PACS node or the PACS Simulator to begin processing.
          </p>
        </div>
      ) : (
        <>
          {/* Search + status filter bar */}
          <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3 mb-4">
            <div className="flex flex-col sm:flex-row sm:items-center gap-3 flex-1 min-w-0">
              <div className="relative w-full sm:w-72 flex-shrink-0">
                <Search className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400 z-10" />
                <input
                  type="text"
                  placeholder="Search by Alias ID or status…"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="input"
                  style={{ paddingLeft: '2.25rem' }}
                />
              </div>
              {/* Pipeline-status filter chips */}
              <div className="flex items-center gap-1.5 flex-wrap">
                <FilterChip label="All" count={totalStudies} active={statusFilter === 'all'} onClick={() => setStatusFilter('all')} />
                {statusCounts.map(([status, count]) => (
                  <FilterChip
                    key={status}
                    label={statusLabel(status)}
                    count={count}
                    active={statusFilter === status}
                    onClick={() => setStatusFilter(status)}
                  />
                ))}
              </div>
            </div>
            <div className="flex items-center gap-3 text-[11px] text-slate-500 flex-shrink-0">
              <span className="tabular-nums">{filteredStudies.length} of {studies.length}</span>
              <span className="text-slate-300">&middot;</span>
              <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" /> Auto-refresh 5s</span>
            </div>
          </div>

          {filteredStudies.length > 0 ? (
            <div className="table-wrap">
              <table className="w-full enterprise-table">
                <thead>
                  <tr>
                    <th style={{ width: '40px' }}>#</th>
                    <th>Study Alias ID</th>
                    <th>Pipeline Status</th>
                    <th className="whitespace-nowrap">PACS</th>
                    <th className="whitespace-nowrap">CLI</th>
                    <th>Received</th>
                    <th>Last Updated</th>
                    <th style={{ width: '96px' }} className="whitespace-nowrap">Age</th>
                  </tr>
                </thead>
                <tbody>
                  {pagedStudies.map((study, idx) => (
                    <tr key={study.alias_id} className="cursor-pointer" onClick={() => router.push(`/studies/${study.alias_id}`)}>
                      <td className="text-[11px] text-slate-600 font-mono tabular-nums">{(currentPage - 1) * PAGE_SIZE + idx + 1}</td>
                      <td>
                        <Link href={`/studies/${study.alias_id}`} title={study.alias_id}
                          className="font-mono text-[12px] text-violet-700 hover:text-violet-800 transition-colors"
                          onClick={(e) => e.stopPropagation()}>
                          {study.alias_id.substring(0, 16)}…
                        </Link>
                      </td>
                      <td><StatusBadge status={study.status} showSpinner /></td>
                      <td className="text-[12px] text-slate-700 whitespace-nowrap">{study.source_ae || '—'}</td>
                      <td className="text-[12px] text-slate-500 whitespace-nowrap">{study.cli_name || '—'}</td>
                      <td className="text-[12px] text-slate-500 font-mono">{formatDateTime(study.created_at)}</td>
                      <td className="text-[12px] text-slate-500 font-mono">{formatDateTime(study.updated_at)}</td>
                      <td className="text-[11px] text-slate-600 whitespace-nowrap">{relativeTime(study.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          {/* Pagination — only when the filtered set exceeds one page */}
          {filteredStudies.length > PAGE_SIZE && (
            <div className="flex items-center justify-between gap-3 mt-4 text-[12px] text-slate-600">
              <span className="tabular-nums">
                Showing {(currentPage - 1) * PAGE_SIZE + 1}–{Math.min(currentPage * PAGE_SIZE, filteredStudies.length)} of {filteredStudies.length}
              </span>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={currentPage <= 1}
                  className="btn-secondary disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Previous
                </button>
                <span className="tabular-nums px-1">Page {currentPage} of {totalPages}</span>
                <button
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={currentPage >= totalPages}
                  className="btn-secondary disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Next
                </button>
              </div>
            </div>
          )}

          {filteredStudies.length === 0 && (
            <div className="text-center py-12 enterprise-card">
              <Search className="h-6 w-6 text-slate-400 mx-auto mb-2" />
              <p className="text-sm text-slate-600">No studies match the current {searchQuery ? 'search' : 'filter'}</p>
              <button onClick={() => { setSearchQuery(''); setStatusFilter('all'); }}
                className="inline-flex items-center gap-1 text-[12px] text-violet-700 hover:text-violet-800 mt-2 transition-colors">
                <X className="h-3 w-3" /> Clear filters
              </button>
            </div>
          )}
        </>
      )}
      </>
    </div>
  );
}

function FilterChip({ label, count, active, onClick }: {
  label: string; count: number; active: boolean; onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[11px] font-semibold transition-all ${
        active ? 'bg-violet-50 border-violet-600/30 text-violet-700' : 'bg-white border-slate-200 text-slate-500 hover:text-slate-700 hover:border-slate-300'
      }`}
    >
      {label}
      <span className={`tabular-nums ${active ? 'text-violet-600' : 'text-slate-400'}`}>{count}</span>
    </button>
  );
}
