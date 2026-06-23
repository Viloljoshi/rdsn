'use client';

import { useRouter } from 'next/navigation';
import {
  Loader2, ShieldCheck, ShieldAlert, ShieldX, Search, X, AlertTriangle, Layers,
} from 'lucide-react';
import Link from 'next/link';
import { useState, useMemo } from 'react';

// PHI-safe verdict record posted by the edge Assurance Gate and persisted by the
// gateway. study_uid_alias is only a trailing UID slice; indicators carry no PHI.
export interface GateResult {
  id: string;
  site: string | null;
  cli_name: string | null;
  study_uid_alias: string;
  status: 'pass' | 'fail';
  state: string | null; // confirmed_clean | suspicious | phi_present
  indicators: string[];
  confidence: number | null;
  instance_count: number | null;
  created_at: string | null;
}

// state → human label + tone. Mirrors the detector's verdict states.
export const GATE_STATE_META: Record<string, { label: string; tone: 'pass' | 'warn' | 'fail' }> = {
  confirmed_clean: { label: 'Confirmed clean', tone: 'pass' },
  suspicious: { label: 'Suspicious', tone: 'warn' },
  phi_present: { label: 'PHI present', tone: 'fail' },
};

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

/** Export the given gate results as a CSV file. PHI-safe — study reference is the
 *  trailing UID slice only; indicators are redacted reason strings. */
export function downloadGateResultsCsv(rows: GateResult[]) {
  const header = ['#', 'Study', 'Verdict', 'Result', 'Instances', 'CLI', 'Confidence', 'Checked', 'Indicators'];
  const body = rows.map((r, i) =>
    [
      i + 1,
      `…${r.study_uid_alias}`,
      r.status,
      r.state ?? '',
      r.instance_count ?? '',
      r.cli_name ?? '',
      typeof r.confidence === 'number' ? `${Math.round(r.confidence * 100)}%` : '',
      r.created_at ?? '',
      (r.indicators ?? []).join('; '),
    ].map(csvCell).join(','),
  );
  const csv = [header.join(','), ...body].join('\r\n');
  const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `assurance-gate-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function GateVerdictBadge({ status }: { status: 'pass' | 'fail' }) {
  if (status === 'pass') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 ring-1 ring-inset ring-emerald-200 px-2.5 py-1 text-[11px] font-semibold text-emerald-700">
        <ShieldCheck className="h-3 w-3" /> Pass
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 ring-1 ring-inset ring-rose-200 px-2.5 py-1 text-[11px] font-semibold text-rose-700">
      <ShieldX className="h-3 w-3" /> Fail
    </span>
  );
}

function StateChip({ state }: { state: string | null }) {
  if (!state) return <span className="text-slate-400">—</span>;
  const meta = GATE_STATE_META[state] ?? { label: state, tone: 'warn' as const };
  const cls = meta.tone === 'pass'
    ? 'bg-emerald-50 ring-emerald-200 text-emerald-700'
    : meta.tone === 'fail'
      ? 'bg-rose-50 ring-rose-200 text-rose-700'
      : 'bg-amber-50 ring-amber-200 text-amber-700';
  return (
    <span className={`inline-flex items-center rounded-md ring-1 ring-inset px-2 py-0.5 text-[11px] font-medium ${cls}`}>
      {meta.label}
    </span>
  );
}

/** Presentational list of Assurance Gate verdicts. The owning page fetches the
 *  data (so it can host the Export CSV / Refresh actions in the header). */
export default function AssuranceGateView({ results, loaded, isLoading, error }: {
  results: GateResult[];
  loaded: boolean;
  isLoading: boolean;
  error?: { status?: number } | null;
}) {
  const router = useRouter();
  const [searchQuery, setSearchQuery] = useState('');
  const [verdictFilter, setVerdictFilter] = useState<'all' | 'pass' | 'fail'>('all');

  const total = results.length;
  const passed = results.filter((r) => r.status === 'pass').length;
  const failed = results.filter((r) => r.status === 'fail').length;

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return results.filter((r) => {
      if (verdictFilter !== 'all' && r.status !== verdictFilter) return false;
      if (!q) return true;
      return r.study_uid_alias.toLowerCase().includes(q)
        || (r.site ?? '').toLowerCase().includes(q)
        || (r.state ?? '').toLowerCase().includes(q);
    });
  }, [results, searchQuery, verdictFilter]);

  const KPI_CARDS = [
    { label: 'Studies Checked', value: total, sublabel: 'Through the gate', icon: Layers, iconBg: 'bg-violet-50 ring-violet-600/15', iconColor: 'text-violet-600', valueColor: 'text-slate-900', accent: 'from-violet-500 to-indigo-500' },
    { label: 'Passed', value: passed, sublabel: 'Confirmed clean', icon: ShieldCheck, iconBg: 'bg-emerald-50 ring-emerald-600/15', iconColor: 'text-emerald-600', valueColor: 'text-emerald-700', accent: 'from-emerald-500 to-violet-500' },
    { label: 'Failed', value: failed, sublabel: 'PHI or suspicious', icon: ShieldAlert, iconBg: 'bg-rose-50 ring-rose-600/15', iconColor: 'text-rose-600', valueColor: failed > 0 ? 'text-rose-700' : 'text-slate-900', accent: 'from-rose-500 to-orange-500' },
  ];

  return (
    <>
      {/* KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-6 lg:mb-7">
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

      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-[13px] text-amber-800 flex items-center gap-2.5">
          <AlertTriangle className="h-4 w-4 flex-shrink-0 text-amber-600" />
          <div><span className="font-medium">Connection Warning</span><span className="text-amber-700/80 ml-1">&mdash; Unable to refresh gate results. Retrying automatically.</span></div>
        </div>
      )}

      {isLoading && !loaded ? (
        <div className="flex flex-col items-center justify-center py-16 text-sm enterprise-card">
          <Loader2 className="w-6 h-6 mb-3 animate-spin text-violet-600" />
          <p className="text-sm font-medium text-slate-600">Loading gate results</p>
          <p className="text-[12px] text-slate-400 mt-0.5">Fetching Assurance Gate verdicts…</p>
        </div>
      ) : error && !loaded ? (
        <div className="rounded-xl bg-rose-50 border border-rose-200 px-6 py-5 text-center">
          <AlertTriangle className="h-6 w-6 text-rose-500 mx-auto mb-2" />
          <p className="text-sm font-medium text-rose-700">Unable to Load Gate Results</p>
          <p className="text-[12px] text-rose-600/80 mt-1">Check your connection and ensure the gateway is running.</p>
        </div>
      ) : loaded && results.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 text-center enterprise-card">
          <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-slate-100 ring-1 ring-inset ring-slate-200 mb-5">
            <ShieldCheck className="h-7 w-7 text-slate-400" />
          </div>
          <p className="text-sm font-semibold text-slate-700">No Studies Checked Yet</p>
          <p className="text-[12px] text-slate-500 mt-1.5 max-w-sm">
            Point an anonymiser at a registered <span className="font-medium text-slate-600">*_Assurance</span> modality.
            The gate re-verifies each study (tags + burnt-in pixels) and its verdict appears here.
          </p>
        </div>
      ) : (
        <>
          {/* Search + verdict filter bar */}
          <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3 mb-4">
            <div className="flex flex-col sm:flex-row sm:items-center gap-3 flex-1 min-w-0">
              <div className="relative w-full sm:w-72 flex-shrink-0">
                <Search className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400 z-10" />
                <input
                  type="text"
                  placeholder="Search by study, site or state…"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="input"
                  style={{ paddingLeft: '2.25rem' }}
                />
              </div>
              <div className="flex items-center gap-1.5 flex-wrap">
                <FilterChip label="All" count={total} active={verdictFilter === 'all'} onClick={() => setVerdictFilter('all')} />
                <FilterChip label="Passed" count={passed} active={verdictFilter === 'pass'} onClick={() => setVerdictFilter('pass')} />
                <FilterChip label="Failed" count={failed} active={verdictFilter === 'fail'} onClick={() => setVerdictFilter('fail')} />
              </div>
            </div>
            <div className="flex items-center gap-3 text-[11px] text-slate-500 flex-shrink-0">
              <span className="tabular-nums">{filtered.length} of {total}</span>
              <span className="text-slate-300">&middot;</span>
              <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" /> Auto-refresh 5s</span>
            </div>
          </div>

          {filtered.length > 0 ? (
            <div className="table-wrap">
              <table className="w-full enterprise-table">
                <thead>
                  <tr>
                    <th style={{ width: '40px' }}>#</th>
                    <th>Study</th>
                    <th>Verdict</th>
                    <th>Result</th>
                    <th className="whitespace-nowrap">Instances</th>
                    <th className="whitespace-nowrap">CLI</th>
                    <th>Checked</th>
                    <th style={{ width: '96px' }} className="whitespace-nowrap">Age</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((r, idx) => (
                    <tr key={r.id} className="cursor-pointer" onClick={() => router.push(`/studies/gate/${r.id}`)}>
                      <td className="text-[11px] text-slate-600 font-mono tabular-nums">{idx + 1}</td>
                      <td>
                        <Link href={`/studies/gate/${r.id}`} title={`study …${r.study_uid_alias}`}
                          className="font-mono text-[12px] text-violet-700 hover:text-violet-800 transition-colors"
                          onClick={(e) => e.stopPropagation()}>
                          …{r.study_uid_alias}
                        </Link>
                      </td>
                      <td><GateVerdictBadge status={r.status} /></td>
                      <td><StateChip state={r.state} /></td>
                      <td className="text-[12px] text-slate-700 tabular-nums">{r.instance_count ?? '—'}</td>
                      <td className="text-[12px] text-slate-500 whitespace-nowrap">{r.cli_name || '—'}</td>
                      <td className="text-[12px] text-slate-500 font-mono">{formatDateTime(r.created_at)}</td>
                      <td className="text-[11px] text-slate-600 whitespace-nowrap">{relativeTime(r.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="text-center py-12 enterprise-card">
              <Search className="h-6 w-6 text-slate-400 mx-auto mb-2" />
              <p className="text-sm text-slate-600">No gate results match the current {searchQuery ? 'search' : 'filter'}</p>
              <button onClick={() => { setSearchQuery(''); setVerdictFilter('all'); }}
                className="inline-flex items-center gap-1 text-[12px] text-violet-700 hover:text-violet-800 mt-2 transition-colors">
                <X className="h-3 w-3" /> Clear filters
              </button>
            </div>
          )}
        </>
      )}
    </>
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
