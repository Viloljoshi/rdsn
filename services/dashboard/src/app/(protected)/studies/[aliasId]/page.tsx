'use client';

import { useState, use } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { StatusBadge } from '@/components/StatusBadge';
import { PipelineProgress } from '@/components/PipelineProgress';
import { ArrowLeft, Download, Loader2, Upload } from 'lucide-react';
import Link from 'next/link';
import { authToken } from '@/lib/auth-token';

interface StudyDetail {
  alias_id: string;
  status: string;
  sha256_anonymised: string | null;
  sha256_restored: string | null;
  created_at: string | null;
  updated_at: string | null;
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
    mutate(); // refresh status (will transition to delivered)
  }

  const canDownload = study?.status === 'anonymised' || study?.status === 'delivered';
  const canRestore = study?.status === 'anonymised' || study?.status === 'delivered';

  if (error && !study) {
    return (
      <div className="py-8 text-center text-gray-500 text-sm">
        {error?.status === 404 ? 'Study not found.' : 'Unable to load study — please try again.'}
      </div>
    );
  }

  return (
    <div className="max-w-3xl mx-auto">
      <Link href="/studies" className="inline-flex items-center gap-1 text-sm text-gray-500 hover:text-gray-900 mb-4">
        <ArrowLeft className="w-4 h-4" /> Back to Studies
      </Link>

      {!study && (
        <div className="flex items-center justify-center py-16 text-gray-400 text-sm">
          <Loader2 className="w-4 h-4 mr-2 animate-spin" /> Loading…
        </div>
      )}

      {study && (
        <>
          {/* Header */}
          <div className="bg-white rounded-xl border border-gray-200 p-6 mb-6">
            <div className="flex items-center justify-between mb-4">
              <h1 className="text-lg font-bold text-gray-900 font-mono text-sm">{study.alias_id}</h1>
              <StatusBadge status={study.status} showSpinner />
            </div>
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
              <div>
                <dt className="text-gray-500">Received</dt>
                <dd className="text-gray-900">{study.created_at ? new Date(study.created_at).toLocaleString() : '—'}</dd>
              </div>
              <div>
                <dt className="text-gray-500">Updated</dt>
                <dd className="text-gray-900">{study.updated_at ? new Date(study.updated_at).toLocaleString() : '—'}</dd>
              </div>
              {study.sha256_anonymised && (
                <div className="col-span-2">
                  <dt className="text-gray-500">SHA-256 (anonymised)</dt>
                  <dd className="font-mono text-xs text-gray-600 break-all">{study.sha256_anonymised}</dd>
                </div>
              )}
              {study.sha256_restored && (
                <div className="col-span-2">
                  <dt className="text-gray-500">SHA-256 (restored)</dt>
                  <dd className="font-mono text-xs text-gray-600 break-all">{study.sha256_restored}</dd>
                </div>
              )}
            </dl>
          </div>

          {/* Pipeline */}
          <div className="bg-white rounded-xl border border-gray-200 p-6 mb-6">
            <h2 className="text-sm font-semibold text-gray-700 mb-4">Pipeline Status</h2>
            <PipelineProgress status={study.status} updatedAt={study.updated_at} />
          </div>

          {/* Actions */}
          <div className="bg-white rounded-xl border border-gray-200 p-6 space-y-4">
            <h2 className="text-sm font-semibold text-gray-700">Actions</h2>

            {/* Download anonymised */}
            <div>
              <button
                onClick={handleDownload}
                disabled={!canDownload}
                className="inline-flex items-center gap-2 rounded-lg bg-teal-600 hover:bg-teal-700 disabled:bg-gray-200 disabled:text-gray-400 text-white font-medium py-2 px-4 text-sm transition-colors"
              >
                <Download className="w-4 h-4" />
                Download Anonymised DICOM
              </button>
              {!canDownload && (
                <p className="mt-1 text-xs text-gray-400">Available when status is &apos;anonymised&apos; or &apos;delivered&apos;.</p>
              )}
            </div>

            {/* Restore upload */}
            {canRestore && restoreStatus !== 'success' && (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Upload processed DICOM (.dcm)
                </label>
                <label
                  className={`inline-flex items-center gap-2 rounded-lg border-2 border-dashed px-4 py-2 text-sm cursor-pointer transition-colors
                    ${restoreStatus === 'uploading' ? 'border-gray-200 text-gray-300 cursor-not-allowed' : 'border-blue-300 text-blue-600 hover:border-blue-500 hover:bg-blue-50'}`}
                >
                  {restoreStatus === 'uploading' ? (
                    <><Loader2 className="w-4 h-4 animate-spin" /> Uploading…</>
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
                  <p className="mt-2 text-sm text-red-600" role="alert">{restoreError}</p>
                )}
              </div>
            )}

            {restoreStatus === 'success' && (
              <div className="rounded-lg bg-green-50 border border-green-200 px-4 py-3 text-sm text-green-800">
                Restore started — the pipeline will update within seconds.
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
