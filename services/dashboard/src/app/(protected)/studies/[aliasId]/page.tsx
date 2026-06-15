'use client';

import { useState, use } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import { PipelineProgress, AI_ROUTING_STATUSES } from '@/components/PipelineProgress';
import {
  ArrowLeft, Download, Loader2, Upload, Clock, Hash, Calendar,
  ShieldCheck, ShieldX, FlaskConical,
  Shield, FileCheck, AlertTriangle, CheckCircle2, Copy, Info, Activity,
  Server, Layers, Terminal,
} from 'lucide-react';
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
  // Non-PHI provenance/audit reported by the edge.
  files_received?: number | null;
  modality?: string | null;
  source_ae?: string | null;
  anon_profile?: string | null;
  compliance_codes?: string[] | null;
  // AI routing fields (present when study matched a routing rule)
  rule_name?: string | null;
  destination_name?: string | null;
}

// PS3.15 de-identification code → short label (for the anonymisation summary).
const COMPLIANCE_LABELS: Record<string, string> = {
  '113100': 'Basic Profile',
  '113106': 'Retain Modified Dates',
  '113108': 'Retain Patient Characteristics',
  '113111': 'Retain Safe Private',
};

interface AuditEvent {
  id: number;
  event_type: string;
  alias_id: string | null;
  metadata: Record<string, unknown> | null;
}

interface AuditResponse {
  events: AuditEvent[];
}

function formatDateTime(iso: string | null): string {
  if (!iso) return '\u2014';
  const d = new Date(iso);
  return d.toLocaleDateString('en-GB', {
    day: '2-digit', month: 'short', year: 'numeric',
  }) + ' at ' + d.toLocaleTimeString('en-GB', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

function copyToClipboard(text: string) {
  navigator.clipboard.writeText(text).catch(() => {});
}

export default function StudyDetailPage({ params }: { params: Promise<{ aliasId: string }> }) {
  const { aliasId } = use(params);
  const { logout, role } = useAuth();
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

  const assuranceQuery = `/audit-events?event_types=assurance_blocked&event_types=assurance_passed&event_types=assurance_verify_blocked&event_types=assurance_verify_passed&alias_id=${aliasId}&limit=10`;
  const { data: assuranceData } = useSWR<AuditResponse>(
    aliasId ? assuranceQuery : null,
    fetcher,
  );

  const [restoreStatus, setRestoreStatus] = useState<
    'idle' | 'uploading' | 'success' | 'error' | 'conflict'
  >('idle');
  const [restoreError, setRestoreError] = useState<string | null>(null);

  const [downloadStatus, setDownloadStatus] = useState<'idle' | 'loading' | 'error'>('idle');
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const [unblockStatus, setUnblockStatus] = useState<'idle' | 'loading' | 'error'>('idle');
  const [unblockError, setUnblockError] = useState<string | null>(null);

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
        setRestoreError('Study is not yet anonymised \u2014 cannot restore at this stage.');
      } else {
        setRestoreStatus('error');
        setRestoreError(`Upload failed (HTTP ${res.status}) \u2014 please try again.`);
      }
    } catch {
      setRestoreStatus('error');
      setRestoreError('Upload failed \u2014 please check your connection and try again.');
    }
  }

  async function handleUnblock() {
    setUnblockStatus('loading');
    setUnblockError(null);
    try {
      const res = await apiFetch(`/studies/${aliasId}/unblock`, { method: 'PATCH' });
      if (res.ok) {
        setUnblockStatus('idle');
        mutate();
      } else {
        const body = await res.json().catch(() => ({}));
        setUnblockStatus('error');
        setUnblockError(
          body?.error?.message ?? `Unblock failed (HTTP ${res.status}) — please try again.`
        );
      }
    } catch {
      setUnblockStatus('error');
      setUnblockError('Unblock failed — please check your connection and try again.');
    }
  }

  async function handleDownload() {
    setDownloadStatus('loading');
    setDownloadError(null);
    try {
      const apiBase = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
      const token = authToken.get();
      const res = await fetch(`${apiBase}/studies/${aliasId}/anonymised`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) {
        setDownloadStatus('error');
        setDownloadError(`Download failed (HTTP ${res.status}) — please try again.`);
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${aliasId}_anonymised.zip`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 100);
      setDownloadStatus('idle');
      mutate();
    } catch {
      setDownloadStatus('error');
      setDownloadError('Download failed — please check your connection and try again.');
    }
  }

  const AI_RESULT_STATUSES = new Set([
    'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
  ]);

  // Anonymised file exists for all statuses that come after anonymisation completes.
  const DOWNLOAD_ALLOWED_STATUSES = new Set([
    'anonymised', 'delivered',
    'restoring', 'restored',
    'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
  ]);
  const canDownload = study ? DOWNLOAD_ALLOWED_STATUSES.has(study.status) : false;
  const canRestore = study?.status === 'anonymised' || study?.status === 'delivered';
  const canUnblock = study?.status === 'blocked' && role === 'admin';

  // Derive the most recent assurance event for this study
  const assuranceEvents = assuranceData?.events ?? [];
  const latestAssurance = assuranceEvents.length > 0 ? assuranceEvents[0] : null;
  const isAssuranceBlocked = latestAssurance?.event_type === 'assurance_blocked' || latestAssurance?.event_type === 'assurance_verify_blocked';
  const isAssurancePassed  = latestAssurance?.event_type === 'assurance_passed' || latestAssurance?.event_type === 'assurance_verify_passed';
  const blockedTags = isAssuranceBlocked && latestAssurance?.metadata
    ? (latestAssurance.metadata['blocked_tags'] as string[] | undefined)
    : undefined;

  if (error && !study) {
    return (
      <div className="flex items-center justify-center py-20">
        <div className="enterprise-card px-8 py-8 text-center max-w-sm">
          <AlertTriangle className="h-8 w-8 text-slate-500 mx-auto mb-3" />
          <p className="text-sm font-semibold text-slate-300 mb-1">
            {error?.status === 404 ? 'Study Not Found' : 'Unable to Load Study'}
          </p>
          <p className="text-[12px] text-slate-500">
            {error?.status === 404
              ? 'The requested study alias does not exist in the pipeline.'
              : 'Please check your connection and try again.'}
          </p>
          <Link
            href="/studies"
            className="inline-flex items-center gap-1.5 mt-4 text-[12px] text-indigo-400 hover:text-indigo-300 transition-colors"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Back to Study Management
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto">
      {/* Breadcrumb back link */}
      <Link
        href="/studies"
        className="inline-flex items-center gap-1.5 text-[12px] text-slate-500 hover:text-slate-300 transition-colors mb-6 group"
      >
        <ArrowLeft className="w-3.5 h-3.5 group-hover:-translate-x-0.5 transition-transform" />
        Back to Study Management
      </Link>

      {/* Loading */}
      {!study && (
        <div className="flex flex-col items-center justify-center py-20 text-slate-500 text-sm">
          <Loader2 className="w-6 h-6 mb-3 animate-spin text-indigo-400" />
          <p className="text-sm font-medium text-slate-400">Loading study details</p>
          <p className="text-[12px] text-slate-600 mt-0.5">Fetching data for {aliasId.substring(0, 12)}...</p>
        </div>
      )}

      {study && (
        <div className="space-y-5">
          {/* ── Header Card: Study Identity ── */}
          <div className="enterprise-card bg-gradient-to-br from-slate-900/80 to-slate-800/40 p-6">
            <div className="flex items-start justify-between mb-6">
              <div>
                <p className="section-label mb-2">Study Identifier</p>
                <div className="flex items-center gap-3">
                  <h1 className="text-base font-bold text-white font-mono tracking-tight">{study.alias_id}</h1>
                  <button
                    onClick={() => copyToClipboard(study.alias_id)}
                    className="text-slate-600 hover:text-slate-400 transition-colors"
                    title="Copy Study ID to clipboard"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
              <StatusBadge status={study.status} showSpinner />
            </div>

            {/* Metadata Grid */}
            <div className="grid grid-cols-2 gap-5">
              <div className="flex items-start gap-3">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <Calendar className="h-4 w-4 text-slate-500" />
                </div>
                <div>
                  <p className="field-label">Date Received</p>
                  <p className="field-value">{formatDateTime(study.created_at)}</p>
                </div>
              </div>
              <div className="flex items-start gap-3">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <Clock className="h-4 w-4 text-slate-500" />
                </div>
                <div>
                  <p className="field-label">Last Updated</p>
                  <p className="field-value">{formatDateTime(study.updated_at)}</p>
                </div>
              </div>
              <div className="flex items-start gap-3">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <FileCheck className="h-4 w-4 text-slate-500" />
                </div>
                <div>
                  <p className="field-label">Files / Modality</p>
                  <p className="field-value">
                    {study.files_received ?? '—'}{study.modality ? ` · ${study.modality}` : ''}
                  </p>
                </div>
              </div>
              <div className="flex items-start gap-3">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                  <Server className="h-4 w-4 text-slate-500" />
                </div>
                <div>
                  <p className="field-label">Source AE</p>
                  <p className="field-value">{study.source_ae || '—'}</p>
                </div>
              </div>
            </div>
          </div>

          {/* ── Anonymisation Summary (non-PHI: profile + PS3.15 codes) ── */}
          {(study.anon_profile || (study.compliance_codes && study.compliance_codes.length > 0)) && (
            <div className="enterprise-card p-6">
              <div className="flex items-center gap-2 mb-3">
                <ShieldCheck className="h-4 w-4 text-emerald-500" />
                <h3 className="text-sm font-semibold text-slate-200">Anonymisation</h3>
                <span className="text-[11px] text-slate-500">profile + PS3.15 de-identification options (no PHI)</span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {study.anon_profile && (
                  <span className="inline-flex items-center gap-1.5 rounded-md bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] px-2.5 py-1 text-[12px] text-slate-200">
                    <Layers className="h-3 w-3 text-slate-400" /> {study.anon_profile}
                  </span>
                )}
                {(study.compliance_codes ?? []).map((code) => (
                  <span key={code} title={code}
                    className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500/10 ring-1 ring-inset ring-emerald-500/20 px-2.5 py-1 text-[12px] text-emerald-300">
                    {COMPLIANCE_LABELS[code] ?? code}
                  </span>
                ))}
              </div>
              <p className="mt-3 text-[11px] text-slate-500 leading-relaxed">
                The full <span className="text-slate-400">PS3.15 Basic Confidentiality Profile</span> (~600
                attributes) was applied — identifiers removed, blanked, dummied or UID-remapped per the standard,
                with any profile overrides above. Per-field handling for this study is viewable on the edge only
                (it would expose PHI), via <code className="text-slate-400">rshield ledger show</code>.
              </p>
            </div>
          )}

          {/* ── Re-identification pointer (PHI lives only on the edge) ── */}
          <div className="card-section">
            <div className="flex items-center gap-2 mb-2">
              <Terminal className="h-4 w-4 text-violet-400" />
              <h3 className="text-sm font-semibold text-slate-200">Re-identify (edge-only)</h3>
            </div>
            <p className="text-[12px] text-slate-500 mb-2">
              Original patient identity never leaves the hospital edge. To view it, run this on the edge box:
            </p>
            <div className="flex items-center gap-2">
              <code className="flex-1 rounded-md bg-black/40 ring-1 ring-inset ring-white/[0.06] px-3 py-2 text-[12px] text-slate-300 break-all">
                rshield ledger show {study.alias_id}
              </code>
              <button
                onClick={() => copyToClipboard(`rshield ledger show ${study.alias_id}`)}
                className="rounded-md bg-white/[0.04] ring-1 ring-inset ring-white/[0.06] p-2 text-slate-400 hover:text-slate-200"
                title="Copy command">
                <Copy className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          {/* ── File Integrity Section ── */}
          {(study.sha256_anonymised || study.sha256_restored) && (
            <div className="enterprise-card p-6">
              <div className="flex items-center gap-3 mb-5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/10 ring-1 ring-inset ring-emerald-500/20">
                  <Shield className="h-4 w-4 text-emerald-400" />
                </div>
                <div>
                  <h2 className="text-[14px] font-semibold text-white">File Integrity Verification</h2>
                  <p className="text-[11px] text-slate-500">SHA-256 cryptographic hashes for chain-of-custody</p>
                </div>
              </div>

              <div className="space-y-4">
                {study.sha256_anonymised && (
                  <div className="rounded-lg bg-white/[0.02] border border-white/[0.04] px-4 py-3">
                    <div className="flex items-center justify-between mb-1.5">
                      <div className="flex items-center gap-2">
                        <Hash className="h-3 w-3 text-emerald-500" />
                        <span className="field-label mb-0">Anonymised File Hash (SHA-256)</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <FileCheck className="h-3 w-3 text-emerald-500" />
                        <span className="text-[10px] font-semibold text-emerald-400 uppercase tracking-wide">Verified</span>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <p className="font-mono text-[11px] text-slate-400 break-all leading-relaxed flex-1">
                        {study.sha256_anonymised}
                      </p>
                      <button
                        onClick={() => copyToClipboard(study.sha256_anonymised!)}
                        className="text-slate-600 hover:text-slate-400 transition-colors flex-shrink-0"
                        title="Copy hash"
                      >
                        <Copy className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                )}
                {study.sha256_restored && (
                  <div className="rounded-lg bg-white/[0.02] border border-white/[0.04] px-4 py-3">
                    <div className="flex items-center justify-between mb-1.5">
                      <div className="flex items-center gap-2">
                        <Hash className="h-3 w-3 text-violet-500" />
                        <span className="field-label mb-0">Restored File Hash (SHA-256)</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <FileCheck className="h-3 w-3 text-violet-500" />
                        <span className="text-[10px] font-semibold text-violet-400 uppercase tracking-wide">Verified</span>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <p className="font-mono text-[11px] text-slate-400 break-all leading-relaxed flex-1">
                        {study.sha256_restored}
                      </p>
                      <button
                        onClick={() => copyToClipboard(study.sha256_restored!)}
                        className="text-slate-600 hover:text-slate-400 transition-colors flex-shrink-0"
                        title="Copy hash"
                      >
                        <Copy className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* ── Pipeline Progress ── */}
          <div className="enterprise-card p-6">
            <div className="flex items-center gap-3 mb-6">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/10 ring-1 ring-inset ring-indigo-500/20">
                <Activity className="h-4 w-4 text-indigo-400" />
              </div>
              <div>
                <h2 className="text-[14px] font-semibold text-white">Pipeline Status</h2>
                <p className="text-[11px] text-slate-500">
                  {AI_ROUTING_STATUSES.has(study.status)
                    ? 'End-to-end assurance workflow'
                    : 'End-to-end DICOM processing workflow'}
                </p>
              </div>
            </div>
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
          <div className="enterprise-card p-6 space-y-5">
            <div className="flex items-center gap-3">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-500/10 ring-1 ring-inset ring-violet-500/20">
                <Download className="h-4 w-4 text-violet-400" />
              </div>
              <div>
                <h2 className="text-[14px] font-semibold text-white">Study Actions</h2>
                <p className="text-[11px] text-slate-500">Download anonymised files or upload restored DICOM</p>
              </div>
            </div>

            {/* Download anonymised */}
            <div className="rounded-lg bg-white/[0.02] border border-white/[0.04] p-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-[13px] font-medium text-slate-200">Download Anonymised DICOM</p>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    {canDownload
                      ? 'Anonymised study file is ready for download.'
                      : 'Available once the study reaches \u201canonymised\u201d or \u201cdelivered\u201d status.'}
                  </p>
                </div>
                <button
                  onClick={handleDownload}
                  disabled={!canDownload || downloadStatus === 'loading'}
                  className="inline-flex items-center gap-2 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 disabled:from-slate-800 disabled:to-slate-800 disabled:text-slate-600 disabled:ring-1 disabled:ring-white/[0.06] text-white font-semibold py-2.5 px-5 text-[13px] transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:shadow-none"
                >
                  {downloadStatus === 'loading' ? (
                    <><Loader2 className="w-4 h-4 animate-spin" /> Downloading...</>
                  ) : (
                    <><Download className="w-4 h-4" /> Download</>
                  )}
                </button>
              </div>
              {downloadStatus === 'error' && downloadError && (
                <div className="mt-3 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-3 text-[13px] text-rose-300 flex items-center gap-2" role="alert">
                  <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                  {downloadError}
                </div>
              )}
            </div>

            {/* Restore upload */}
            {canRestore && restoreStatus !== 'success' && (
              <div className="rounded-lg bg-white/[0.02] border border-white/[0.04] p-4">
                <div className="mb-3">
                  <p className="text-[13px] font-medium text-slate-200">Upload &amp; Restore DICOM</p>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    Upload a processed DICOM file (.dcm) to restore original PHI data from the secure ledger.
                  </p>
                </div>
                <label
                  className={`inline-flex items-center gap-2.5 rounded-lg border-2 border-dashed px-5 py-3 text-[13px] font-medium cursor-pointer transition-all duration-200
                    ${restoreStatus === 'uploading'
                      ? 'border-slate-700 text-slate-600 cursor-not-allowed'
                      : 'border-indigo-500/30 text-indigo-300 hover:border-indigo-500/60 hover:bg-indigo-500/[0.05]'
                    }`}
                >
                  {restoreStatus === 'uploading' ? (
                    <><Loader2 className="w-4 h-4 animate-spin" /> Uploading file...</>
                  ) : (
                    <><Upload className="w-4 h-4" /> Select DICOM File (.dcm)</>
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
                  <div className="mt-3 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-3 text-[13px] text-rose-300 flex items-center gap-2" role="alert">
                    <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                    {restoreError}
                  </div>
                )}
              </div>
            )}

            {restoreStatus === 'success' && (
              <div className="rounded-lg bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-3 text-[13px] text-emerald-300 flex items-center gap-2">
                <CheckCircle2 className="h-4 w-4 flex-shrink-0" />
                <div>
                  <span className="font-medium">Restore Initiated</span>
                  <span className="text-emerald-400/70 ml-1">&mdash; Pipeline status will update within seconds.</span>
                </div>
              </div>
            )}

            {/* Unblock — admin only, blocked studies only */}
            {canUnblock && (
              <div className="rounded-lg bg-white/[0.02] border border-rose-500/20 p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-[13px] font-medium text-slate-200">
                      {isAssuranceBlocked ? 'Anonymise & Retry' : 'Unblock Study'}
                    </p>
                    <p className="text-[11px] text-slate-500 mt-0.5">
                      {isAssuranceBlocked
                        ? 'PHI found in original files. Triggers anonymisation then re-forwards to AI vendor.'
                        : 'Re-enters the anonymisation pipeline. Ensure the upstream issue is resolved first.'}
                    </p>
                  </div>
                  <button
                    onClick={handleUnblock}
                    disabled={unblockStatus === 'loading'}
                    className="inline-flex items-center gap-2 rounded-lg bg-rose-600 hover:bg-rose-500 disabled:bg-slate-800 disabled:text-slate-600 disabled:ring-1 disabled:ring-white/[0.06] text-white font-semibold py-2.5 px-5 text-[13px] transition-all duration-200"
                  >
                    {unblockStatus === 'loading' ? (
                      <><Loader2 className="w-4 h-4 animate-spin" /> {isAssuranceBlocked ? 'Anonymising...' : 'Unblocking...'}</>
                    ) : (
                      <><ShieldX className="w-4 h-4" /> {isAssuranceBlocked ? 'Anonymise & Retry' : 'Unblock'}</>
                    )}
                  </button>
                </div>
                {unblockStatus === 'error' && unblockError && (
                  <div className="mt-3 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-3 text-[13px] text-rose-300 flex items-center gap-2" role="alert">
                    <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                    {unblockError}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* ── Info notice ── */}
          <div className="flex items-start gap-2.5 px-1 text-[11px] text-slate-600">
            <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
            <p>
              This page auto-refreshes every 3 seconds. All pipeline operations are logged in the
              <Link href="/audit" className="text-indigo-400/70 hover:text-indigo-300 ml-1">Audit Trail</Link>.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
