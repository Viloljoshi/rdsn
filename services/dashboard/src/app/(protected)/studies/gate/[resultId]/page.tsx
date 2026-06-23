'use client';

import { use } from 'react';
import type { ReactNode } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher } from '@/lib/api-client';
import {
  ArrowLeft, Loader2, AlertTriangle, ShieldCheck, ShieldX,
  Calendar, Terminal, Layers, Inbox, ScanText, ScanLine, Gavel,
  CheckCircle2, Info, EyeOff,
} from 'lucide-react';
import Link from 'next/link';
import type { LucideIcon } from 'lucide-react';
import { GateVerdictBadge, GATE_STATE_META, type GateResult } from '@/components/AssuranceGateView';

function formatDateTime(iso: string | null): string {
  if (!iso) return '—';
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : iso.replace(' ', 'T') + 'Z');
  return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
    + ' at ' + d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
}

// Per-state plain-language explanation shown under the verdict.
const STATE_BLURB: Record<string, string> = {
  confirmed_clean:
    'The PS3.15 de-identification flag is set and no real or dummy identifiers were found in tags or burnt-in pixels.',
  suspicious:
    'Dummy-looking or placeholder values were detected. A dummy value is never accepted as proof of anonymisation, so the study is held for review.',
  phi_present:
    'Values that look like real identifiers were found in the DICOM tags or burned into the image pixels. The study did not pass.',
};

export default function GateResultDetailPage({ params }: { params: Promise<{ resultId: string }> }) {
  const { resultId } = use(params);
  const { logout } = useAuth();
  const router = useRouter();

  const { data: result, error } = useSWR<GateResult>(
    `/cli/gate/results/${resultId}`,
    fetcher,
    {
      refreshInterval: 10000,
      onError: (err) => { if (err?.status === 401) { logout(); router.replace('/login'); } },
    },
  );

  if (error && !result) {
    return (
      <div className="flex items-center justify-center py-20">
        <div className="enterprise-card px-8 py-8 text-center max-w-sm">
          <AlertTriangle className="h-8 w-8 text-slate-400 mx-auto mb-3" />
          <p className="text-sm font-semibold text-slate-800 mb-1">
            {error?.status === 404 ? 'Gate Result Not Found' : 'Unable to Load Result'}
          </p>
          <p className="text-[12px] text-slate-500">
            {error?.status === 404
              ? 'This Assurance Gate verdict does not exist.'
              : 'Please check your connection and try again.'}
          </p>
          <Link href="/studies/assurance"
            className="inline-flex items-center gap-1.5 mt-4 text-[12px] text-violet-700 hover:text-violet-800 transition-colors">
            <ArrowLeft className="w-3.5 h-3.5" /> Back to Assurance Gate
          </Link>
        </div>
      </div>
    );
  }

  const passed = result?.status === 'pass';
  const stateMeta = result?.state ? (GATE_STATE_META[result.state] ?? { label: result.state, tone: 'warn' as const }) : null;
  const indicators = result?.indicators ?? [];

  // Verification stages — the gate's order of operations. All run before a
  // verdict is posted, so each is "complete"; the final step carries the verdict.
  const stages = [
    { key: 'received', label: 'Study received', icon: Inbox, desc: `${result?.instance_count ?? '—'} instance(s) buffered at the gate` },
    { key: 'tags', label: 'Metadata scan', icon: ScanText, desc: 'All PS3.15 tags scored for residual identifiers' },
    { key: 'pixels', label: 'Burnt-in pixel scan', icon: ScanLine, desc: 'Image pixels OCR-scanned for identifiers burned into the picture' },
    { key: 'verdict', label: 'Verdict', icon: Gavel, desc: passed ? 'Confirmed clean — passed' : 'Did not pass — held' },
  ];

  return (
    <div className="max-w-4xl mx-auto">
      <Link href="/studies/assurance"
        className="inline-flex items-center gap-1.5 text-[12px] text-slate-500 hover:text-slate-700 transition-colors mb-6 group">
        <ArrowLeft className="w-3.5 h-3.5 group-hover:-translate-x-0.5 transition-transform" />
        Back to Assurance Gate
      </Link>

      {!result ? (
        <div className="flex flex-col items-center justify-center py-20 text-sm">
          <Loader2 className="w-6 h-6 mb-3 animate-spin text-violet-600" />
          <p className="text-sm font-medium text-slate-600">Loading gate result</p>
        </div>
      ) : (
        <div className="space-y-5">
          {/* ── Verdict banner ── */}
          <div className={`enterprise-card p-6 border-l-4 ${passed ? 'border-l-emerald-500' : 'border-l-rose-500'}`}>
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className={`flex h-11 w-11 items-center justify-center rounded-xl ring-1 ring-inset ${passed ? 'bg-emerald-50 ring-emerald-200' : 'bg-rose-50 ring-rose-200'}`}>
                  {passed ? <ShieldCheck className="h-5 w-5 text-emerald-600" /> : <ShieldX className="h-5 w-5 text-rose-600" />}
                </div>
                <div>
                  <p className="section-label mb-1">Assurance Gate Verdict</p>
                  <h1 className={`text-lg font-bold tracking-tight ${passed ? 'text-emerald-700' : 'text-rose-700'}`}>
                    {passed ? 'Passed — confirmed clean' : 'Did not pass'}
                  </h1>
                </div>
              </div>
              <div className="flex items-center gap-2 flex-shrink-0">
                <GateVerdictBadge status={result.status} />
                {typeof result.confidence === 'number' && (
                  <span className="inline-flex items-center rounded-md bg-slate-50 ring-1 ring-inset ring-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-600 tabular-nums">
                    {Math.round(result.confidence * 100)}% confidence
                  </span>
                )}
              </div>
            </div>
            {stateMeta && (
              <p className="mt-4 text-[12px] text-slate-600 leading-relaxed">
                <span className="font-semibold text-slate-800">{stateMeta.label}.</span>{' '}
                {result.state ? STATE_BLURB[result.state] : ''}
              </p>
            )}
          </div>

          {/* ── Study identity (PHI-safe) ── */}
          <div className="enterprise-card p-6">
            <p className="section-label mb-4">Checked Study</p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
              <Field icon={Layers} label="Study reference">
                <span className="font-mono">…{result.study_uid_alias}</span>
              </Field>
              <Field icon={Layers} label="Instances verified">{result.instance_count ?? '—'}</Field>
              <Field icon={Terminal} label="CLI">{result.cli_name || '—'}</Field>
              <Field icon={Calendar} label="Checked at">{formatDateTime(result.created_at)}</Field>
            </div>
          </div>

          {/* ── Verification stages ── */}
          <div className="enterprise-card p-6">
            <div className="flex items-center gap-2 mb-5">
              <ScanText className="h-4 w-4 text-violet-500" />
              <h2 className="text-sm font-semibold text-slate-900">Verification Stages</h2>
            </div>
            <ol className="space-y-0">
              {stages.map((stage, i) => {
                const isVerdict = stage.key === 'verdict';
                const Icon = stage.icon;
                const tone = isVerdict
                  ? (passed ? 'emerald' : 'rose')
                  : 'slate';
                const ring = tone === 'emerald' ? 'bg-emerald-50 ring-emerald-200 text-emerald-600'
                  : tone === 'rose' ? 'bg-rose-50 ring-rose-200 text-rose-600'
                  : 'bg-slate-100 ring-slate-200 text-slate-500';
                return (
                  <li key={stage.key} className="flex gap-3.5">
                    <div className="flex flex-col items-center">
                      <div className={`flex h-8 w-8 items-center justify-center rounded-full ring-1 ring-inset ${ring}`}>
                        <Icon className="h-4 w-4" />
                      </div>
                      {i < stages.length - 1 && <span className="w-px flex-1 bg-slate-200 my-1" />}
                    </div>
                    <div className={`pb-5 ${i === stages.length - 1 ? 'pb-0' : ''}`}>
                      <p className="text-[13px] font-semibold text-slate-800">{stage.label}</p>
                      <p className="text-[12px] text-slate-500 mt-0.5">{stage.desc}</p>
                    </div>
                  </li>
                );
              })}
            </ol>
          </div>

          {/* ── Findings ── */}
          <div className="enterprise-card p-6">
            <div className="flex items-center gap-2 mb-4">
              {passed
                ? <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                : <AlertTriangle className="h-4 w-4 text-rose-500" />}
              <h2 className="text-sm font-semibold text-slate-900">Findings</h2>
              {indicators.length > 0 && (
                <span className="text-[11px] text-slate-500 tabular-nums">{indicators.length} indicator(s)</span>
              )}
            </div>

            {indicators.length === 0 ? (
              <div className="rounded-lg bg-emerald-50/60 ring-1 ring-inset ring-emerald-200 px-4 py-3 text-[12px] text-emerald-700 flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 flex-shrink-0" />
                No residual identifiers were flagged in tags or pixels.
              </div>
            ) : (
              <ul className="space-y-2">
                {indicators.map((ind, i) => (
                  <li key={i}
                    className="flex items-start gap-2.5 rounded-lg bg-slate-50 ring-1 ring-inset ring-slate-200 px-3.5 py-2.5">
                    <span className={`mt-0.5 inline-flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full text-[10px] font-bold tabular-nums ${passed ? 'bg-slate-200 text-slate-600' : 'bg-rose-100 text-rose-700'}`}>
                      {i + 1}
                    </span>
                    <span className="text-[12px] text-slate-700 leading-relaxed">{ind}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* ── PHI-safety note ── */}
          <div className="flex items-start gap-2.5 px-1 text-[11px] text-slate-500">
            <EyeOff className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
            <p>
              This view never shows patient data. Findings list the <span className="font-medium text-slate-600">type</span>{' '}
              of issue and a redacted reason only — the actual identifier values, and the image pixels themselves,
              never leave the edge.
            </p>
          </div>

          <div className="flex items-start gap-2.5 px-1 text-[11px] text-slate-500">
            <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
            <p>This page auto-refreshes every 10 seconds.</p>
          </div>
        </div>
      )}
    </div>
  );
}

function Field({ icon: Icon, label, children }: {
  icon: LucideIcon; label: string; children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-3">
      <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-slate-100 ring-1 ring-inset ring-slate-200">
        <Icon className="h-4 w-4 text-slate-500" />
      </div>
      <div className="min-w-0">
        <p className="field-label">{label}</p>
        <p className="field-value break-all">{children}</p>
      </div>
    </div>
  );
}
