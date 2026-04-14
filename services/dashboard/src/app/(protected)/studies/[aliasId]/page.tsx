'use client';

import { useState, use } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import { PipelineProgress } from '@/components/PipelineProgress';
import { ArrowLeft, Download, Loader2, Upload, Clock, Hash, Calendar, ShieldCheck, ShieldX, FlaskConical } from 'lucide-react';
import Link from 'next/link';
import { authToken } from '@/lib/auth-token';
import { ForwardingStatus } from '@/components/ForwardingStatus';

interface StudyDetail {
  alias_id: string;
  status: string;
  sha256_anonymised: string | null;
  sha256_restored: string | null;
  created_at: string | null;
  updated_at: string | null;
  // AI routing fields (present when study matched a routing rule)
  rule_name?: string | null;
  destination_name?: string | null;
}

interface AuditEvent {
  id: number;
  event_type: string;
  alias_id: string | null;
  metadata: Record<string, unknown> | null;
}

interface AuditResponse {
  events: AuditEvent[];
}

export default function StudyDetailPage({ params }: { params: Promise<{ aliasId: string }> }) {
  const { aliasId } = use(params);
  const { logout } = useAuth();
  const router = useRouter();

  const { data: study, error, mutate } = useSWR<StudyDetail>(
    `/studies/${aliasId}`,
    fetcher,
    {
      refreshInterval: 3000,
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const assuranceQuery = `/audit-events?event_types=assurance_blocked&event_types=assurance_passed&alias_id=${aliasId}&limit=10`;
  const { data: assuranceData } = useSWR<AuditResponse>(
    aliasId ? assuranceQuery : null,
    fetcher,
  );

  const [restoreStatus, setRestoreStatus] = useState<
    'idle' | 'uploading' | 'success' | 'error' | 'conflict'
  >('idle');
  const [restoreError, setRestoreError] = useState<string | null>(null);

  async function handleRestoreUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;

    setRestoreStatus('uploading');
    setRestoreError(null);

    const body = new FormData();
    body.append('file', file);

    try {
      const res = await apiFetch(`/studies/${aliasId}/restore`, { method: 'POST', body });

      if (res.status === 202) {
        setRestoreStatus('success');
        mutate();
      } else if (res.status === 409) {
        setRestoreStatus('conflict');
        setRestoreError('Study is not yet anonymised — cannot restore');
      } else {
        setRestoreStatus('error');
        setRestoreError(`Upload failed (${res.status}) — please try again`);
      }
    } catch {
      setRestoreStatus('error');
      setRestoreError('Upload failed — please try again');
    }
  }

  async function handleDownload() {
    const apiBase = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
    const token = authToken.get();
    const res = await fetch(`${apiBase}/studies/${aliasId}/anonymised`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return;
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${aliasId}_anonymised.zip`;
    a.click();
    URL.revokeObjectURL(url);
    mutate();
  }

  const AI_RESULT_STATUSES = new Set([
    'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
  ]);

  const canDownload = study?.status === 'anonymised' || study?.status === 'delivered';
  const canRestore = study?.status === 'anonymised' || study?.status === 'delivered';

  // Derive the most recent assurance event for this study
  const assuranceEvents = assuranceData?.events ?? [];
  const latestAssurance = assuranceEvents.length > 0 ? assuranceEvents[0] : null;
  const isAssuranceBlocked = latestAssurance?.event_type === 'assurance_blocked';
  const isAssurancePassed  = latestAssurance?.event_type === 'assurance_passed';
  const blockedTags = isAssuranceBlocked && latestAssurance?.metadata
    ? (latestAssurance.metadata['blocked_tags'] as string[] | undefined)
    : undefined;

  if (error && !study) {
    return (
      <div className="flex items-center justify-center py-20">
        <div className="rounded-xl bg-slate-900/50 border border-white/[0.06] px-8 py-6 text-center">
          <p className="text-sm text-slate-400">
            {error?.status === 404 ? 'Study not found.' : 'Unable to load study — please try again.'}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto">
      <Link
        href="/studies"
        className="inline-flex items-center gap-1.5 text-[13px] text-slate-500 hover:text-slate-300 transition-colors mb-6 group"
      >
        <ArrowLeft className="w-3.5 h-3.5 group-hover:-translate-x-0.5 transition-transform" />
        Back to Studies
      </Link>

      {!study && (
        <div className="flex items-center justify-center py-20 text-slate-500 text-sm">
          <Loader2 className="w-5 h-5 mr-2.5 animate-spin text-indigo-400" /> Loading study...
        </div>
      )}

      {study && (
        <div className="space-y-5">
          {/* ── Header card ── */}
          <div className="rounded-2xl bg-gradient-to-br from-slate-900/80 to-slate-800/40 border border-white/[0.06] p-6 backdrop-blur-sm">
            <div className="flex items-start justify-between mb-5">
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500 mb-1.5">Study ID</p>
                <h1 className="text-base font-bold text-white font-mono tracking-tight">{study.alias_id}</h1>
              </div>
              <StatusBadge status={study.status} showSpinner />
            </div>

            <div className="grid grid-cols-2 gap-5">
              <div className="flex items-start gap-3">
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <Calendar className="h-3.5 w-3.5 text-slate-500" />
                </div>
                <div>
                  <p className="text-[11px] font-medium text-slate-500">Received</p>
                  <p className="text-[13px] text-slate-200 mt-0.5">{study.created_at ? new Date(study.created_at).toLocaleString() : '—'}</p>
                </div>
              </div>
              <div className="flex items-start gap-3">
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <Clock className="h-3.5 w-3.5 text-slate-500" />
                </div>
                <div>
                  <p className="text-[11px] font-medium text-slate-500">Last Updated</p>
                  <p className="text-[13px] text-slate-200 mt-0.5">{study.updated_at ? new Date(study.updated_at).toLocaleString() : '—'}</p>
                </div>
              </div>

              {study.sha256_anonymised && (
                <div className="col-span-2 flex items-start gap-3">
                  <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                    <Hash className="h-3.5 w-3.5 text-slate-500" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="text-[11px] font-medium text-slate-500">SHA-256 (anonymised)</p>
                    <p className="font-mono text-[11px] text-slate-400 break-all mt-0.5 leading-relaxed">{study.sha256_anonymised}</p>
                  </div>
                </div>
              )}
              {study.sha256_restored && (
                <div className="col-span-2 flex items-start gap-3">
                  <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                    <Hash className="h-3.5 w-3.5 text-slate-500" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="text-[11px] font-medium text-slate-500">SHA-256 (restored)</p>
                    <p className="font-mono text-[11px] text-slate-400 break-all mt-0.5 leading-relaxed">{study.sha256_restored}</p>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* ── Pipeline ── */}
          <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] p-6 backdrop-blur-sm">
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500 mb-5">Pipeline Status</h2>
            <PipelineProgress status={study.status} updatedAt={study.updated_at} />
          </div>

          {/* ── AI Routing section (shown only for routed studies) ── */}
          <ForwardingStatus
            info={{
              status: study.status,
              rule_name: study.rule_name,
              destination_name: study.destination_name,
              updated_at: study.updated_at,
            }}
          />

          {/* ── Assurance Gate status (shown when an assurance event exists) ── */}
          {(isAssurancePassed || isAssuranceBlocked) && (
            <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] p-6 backdrop-blur-sm">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500 mb-4">Assurance Gate</h2>
              {isAssurancePassed && (
                <div className="inline-flex items-center gap-2 rounded-full bg-emerald-500/[0.12] border border-emerald-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-emerald-300">
                  <ShieldCheck className="w-4 h-4" />
                  Assurance: Passed
                </div>
              )}
              {isAssuranceBlocked && (
                <div className="space-y-2">
                  <div className="inline-flex items-center gap-2 rounded-full bg-rose-500/[0.12] border border-rose-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-rose-300">
                    <ShieldX className="w-4 h-4" />
                    Assurance: Blocked
                    {blockedTags && blockedTags.length > 0 && (
                      <span className="font-normal text-rose-400">— {blockedTags.join(', ')}</span>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* ── AI Results section (shown when study carries an AI result status) ── */}
          {AI_RESULT_STATUSES.has(study.status) && (
            <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] p-6 backdrop-blur-sm">
              <div className="flex items-center gap-2 mb-4">
                <FlaskConical className="h-3.5 w-3.5 text-slate-500" />
                <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500">AI Results</h2>
              </div>

              {/* Result status badge */}
              <div className="mb-4">
                {study.status === 'ai_result_received' && (
                  <div className="inline-flex items-center gap-2 rounded-full bg-amber-500/[0.12] border border-amber-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-amber-300">
                    <Loader2 className="w-4 h-4 animate-spin" />
                    Received — pending re-identification
                  </div>
                )}
                {study.status === 'ai_result_available' && (
                  <div className="flex items-center gap-3 flex-wrap">
                    <div className="inline-flex items-center gap-2 rounded-full bg-blue-500/[0.12] border border-blue-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-blue-300">
                      <Download className="w-4 h-4" />
                      Available — stored, pending PACS delivery
                    </div>
                    <button
                      disabled
                      title="Download coming soon"
                      className="inline-flex items-center gap-2 rounded-xl bg-slate-800 disabled:text-slate-600 ring-1 ring-white/[0.06] font-semibold py-2 px-4 text-[13px] cursor-not-allowed"
                    >
                      <Download className="w-4 h-4" />
                      Download Results
                    </button>
                  </div>
                )}
                {study.status === 'ai_result_delivered' && (
                  <div className="inline-flex items-center gap-2 rounded-full bg-emerald-500/[0.12] border border-emerald-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-emerald-300">
                    <ShieldCheck className="w-4 h-4" />
                    Delivered to PACS
                  </div>
                )}
                {study.status === 'ai_result_failed' && (
                  <div className="inline-flex items-center gap-2 rounded-full bg-rose-500/[0.12] border border-rose-500/30 px-3.5 py-1.5 text-[13px] font-semibold text-rose-300">
                    <ShieldX className="w-4 h-4" />
                    Delivery failed
                  </div>
                )}
              </div>

              {/* Informational note */}
              <p className="text-[12px] text-slate-500 leading-relaxed">
                Result files received from AI vendor. Re-identification and delivery handled by result engine.
              </p>
            </div>
          )}

          {/* ── Actions ── */}
          <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] p-6 backdrop-blur-sm space-y-5">
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500">Actions</h2>

            {/* Download anonymised */}
            <div>
              <button
                onClick={handleDownload}
                disabled={!canDownload}
                className="inline-flex items-center gap-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 disabled:from-slate-800 disabled:to-slate-800 disabled:text-slate-600 disabled:ring-1 disabled:ring-white/[0.06] text-white font-semibold py-2.5 px-5 text-[13px] transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:shadow-none"
              >
                <Download className="w-4 h-4" />
                Download Anonymised DICOM
              </button>
              {!canDownload && (
                <p className="mt-2 text-[11px] text-slate-600">Available when status is &apos;anonymised&apos; or &apos;delivered&apos;.</p>
              )}
            </div>

            {/* Restore upload */}
            {canRestore && restoreStatus !== 'success' && (
              <div>
                <p className="text-[13px] font-medium text-slate-300 mb-2">
                  Upload processed DICOM (.dcm)
                </p>
                <label
                  className={`inline-flex items-center gap-2.5 rounded-xl border-2 border-dashed px-5 py-2.5 text-[13px] font-medium cursor-pointer transition-all duration-200
                    ${restoreStatus === 'uploading'
                      ? 'border-slate-700 text-slate-600 cursor-not-allowed'
                      : 'border-indigo-500/30 text-indigo-300 hover:border-indigo-500/60 hover:bg-indigo-500/[0.05]'
                    }`}
                >
                  {restoreStatus === 'uploading' ? (
                    <><Loader2 className="w-4 h-4 animate-spin" /> Uploading...</>
                  ) : (
                    <><Upload className="w-4 h-4" /> Upload &amp; Restore</>
                  )}
                  <input
                    type="file"
                    accept=".dcm"
                    className="sr-only"
                    disabled={restoreStatus === 'uploading'}
                    onChange={handleRestoreUpload}
                  />
                </label>

                {(restoreStatus === 'error' || restoreStatus === 'conflict') && restoreError && (
                  <div className="mt-3 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-300" role="alert">
                    {restoreError}
                  </div>
                )}
              </div>
            )}

            {restoreStatus === 'success' && (
              <div className="rounded-lg bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-3 text-[13px] text-emerald-300">
                Restore started — the pipeline will update within seconds.
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
