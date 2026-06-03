'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { DestinationForm, type DestinationPayload } from '@/components/DestinationForm';
import { MapPin, Plus, Pencil, Trash2, Loader2, CheckCircle2, XCircle } from 'lucide-react';

interface Destination {
  id: number;
  name: string;
  protocol: string;
  endpoint_url: string | null;
  ae_title: string | null;
  host: string | null;
  port: number | null;
  auth_type: string | null;
  enabled: boolean;
  return_method: string | null;
  expected_result_format: string | null;
  result_timeout_hours: number | null;
  created_at: string;
}

interface DestinationsResponse {
  destinations: Destination[];
}

const PROTOCOL_LABELS: Record<string, string> = {
  dicomweb: 'DICOMweb',
  rest: 'REST',
  cstore: 'C-STORE',
};

export default function DestinationsPage() {
  const { logout } = useAuth();
  const router = useRouter();

  const [showCreate, setShowCreate] = useState(false);
  const [editing, setEditing] = useState<Destination | null>(null);
  const [deleteId, setDeleteId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const { data, error, isLoading, mutate } = useSWR<DestinationsResponse>(
    '/destinations',
    fetcher,
    {
      refreshInterval: 0,
      revalidateOnFocus: true,
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const destinations = data?.destinations ?? [];

  function flash(msg: string) {
    setSuccessMsg(msg);
    setTimeout(() => setSuccessMsg(null), 3500);
  }

  async function handleCreate(payload: DestinationPayload) {
    const res = await apiFetch('/destinations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      if (res.status === 422 && j?.detail) {
        const msg = Array.isArray(j.detail)
          ? j.detail.map((d: { msg?: string }) => d.msg).join('; ')
          : String(j.detail);
        throw new Error(msg);
      }
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setShowCreate(false);
    flash('Destination created');
  }

  async function handleEdit(payload: DestinationPayload) {
    if (!editing) return;
    const res = await apiFetch(`/destinations/${editing.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      if (res.status === 422 && j?.detail) {
        const msg = Array.isArray(j.detail)
          ? j.detail.map((d: { msg?: string }) => d.msg).join('; ')
          : String(j.detail);
        throw new Error(msg);
      }
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setEditing(null);
    flash('Destination updated');
  }

  async function handleDelete() {
    if (!deleteId) return;
    setDeleting(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/destinations/${deleteId}`, { method: 'DELETE' });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setActionError(j?.error?.message ?? `HTTP ${res.status}`);
        return;
      }
      await mutate();
      setDeleteId(null);
      flash('Destination deleted');
    } finally {
      setDeleting(false);
    }
  }

  function endpointDisplay(dest: Destination): string {
    if (dest.protocol === 'cstore') {
      const ae = dest.ae_title ?? '?';
      const h = dest.host ?? '?';
      const p = dest.port ?? '?';
      return `AE: ${ae} @ ${h}:${p}`;
    }
    return dest.endpoint_url ?? '—';
  }

  return (
    <div>
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-white">AI Destinations</h1>
          <p className="text-[13px] text-slate-500 mt-0.5">
            {destinations.length > 0
              ? `${destinations.length} destination${destinations.length === 1 ? '' : 's'} configured`
              : 'No destinations configured'}
          </p>
        </div>
        <button
          onClick={() => { setShowCreate(true); setEditing(null); }}
          className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 text-[13px] font-semibold text-white shadow-lg shadow-indigo-500/20 hover:from-indigo-500 hover:to-violet-500 transition-all"
        >
          <Plus className="h-4 w-4" />
          Add Destination
        </button>
      </div>

      {/* Feedback */}
      {successMsg && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-emerald-500/10 border border-emerald-500/20 px-4 py-2.5 text-[13px] text-emerald-400">
          <CheckCircle2 className="h-4 w-4 flex-shrink-0" />
          {successMsg}
        </div>
      )}
      {actionError && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-rose-500/10 border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-400">
          <XCircle className="h-4 w-4 flex-shrink-0" />
          {actionError}
        </div>
      )}

      {/* Create/Edit form panel */}
      {(showCreate || editing) && (
        <div className="mb-6 rounded-2xl bg-slate-900/50 border border-white/[0.06] p-6">
          <h2 className="text-[15px] font-semibold text-white mb-5">
            {editing ? `Edit — ${editing.name}` : 'New Destination'}
          </h2>
          <DestinationForm
            initial={editing ? {
              name: editing.name,
              protocol: editing.protocol as DestinationPayload['protocol'],
              endpoint_url: editing.endpoint_url,
              ae_title: editing.ae_title,
              host: editing.host,
              port: editing.port,
              auth_type: editing.auth_type as DestinationPayload['auth_type'],
              enabled: editing.enabled,
              return_method: (editing.return_method as DestinationPayload['return_method']) ?? 'none',
              expected_result_format: (editing.expected_result_format as DestinationPayload['expected_result_format']) ?? 'auto',
              result_timeout_hours: editing.result_timeout_hours ?? 24,
              tls_required: true,
            } : undefined}
            onSubmit={editing ? handleEdit : handleCreate}
            onCancel={() => { setShowCreate(false); setEditing(null); }}
            submitLabel={editing ? 'Update' : 'Create'}
          />
        </div>
      )}

      {/* Table */}
      <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] overflow-hidden">
        {isLoading ? (
          <div className="flex items-center justify-center py-16 text-slate-500">
            <Loader2 className="h-5 w-5 animate-spin" />
          </div>
        ) : error ? (
          <div className="px-6 py-8 text-center text-[13px] text-rose-400">
            Failed to load destinations — {error.message}
          </div>
        ) : destinations.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <MapPin className="h-10 w-10 text-slate-700" />
            <p className="text-[14px] font-medium text-slate-500">No destinations configured</p>
            <p className="text-[12px] text-slate-600">Add a destination to start routing AI jobs</p>
          </div>
        ) : (
          <table className="w-full">
            <thead>
              <tr className="border-b border-white/[0.06]">
                {['Name', 'Protocol', 'Endpoint', 'Auth', 'Status', ''].map((h) => (
                  <th
                    key={h}
                    className="px-5 py-3.5 text-left uppercase tracking-[0.1em] text-[11px] font-semibold text-slate-500"
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.03]">
              {destinations.map((dest) => (
                <tr key={dest.id} className="hover:bg-white/[0.02] transition-colors">
                  <td className="px-5 py-4 text-[13px] font-medium text-white">{dest.name}</td>
                  <td className="px-5 py-4">
                    <span className="rounded-md bg-indigo-500/10 border border-indigo-500/20 px-2 py-0.5 text-[11px] font-semibold text-indigo-400">
                      {PROTOCOL_LABELS[dest.protocol] ?? dest.protocol}
                    </span>
                  </td>
                  <td className="px-5 py-4 max-w-[240px]">
                    <span className="block truncate text-[12px] font-mono text-slate-400" title={endpointDisplay(dest)}>
                      {endpointDisplay(dest)}
                    </span>
                  </td>
                  <td className="px-5 py-4 text-[12px] text-slate-400 capitalize">
                    {dest.protocol === 'cstore' ? '—' : (dest.auth_type ?? 'none').replace('_', ' ')}
                  </td>
                  <td className="px-5 py-4">
                    {dest.enabled ? (
                      <span className="flex items-center gap-1.5 text-[12px] text-emerald-400">
                        <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                        Active
                      </span>
                    ) : (
                      <span className="flex items-center gap-1.5 text-[12px] text-slate-500">
                        <span className="h-1.5 w-1.5 rounded-full bg-slate-600" />
                        Inactive
                      </span>
                    )}
                  </td>
                  <td className="px-5 py-4">
                    <div className="flex items-center gap-2 justify-end">
                      {deleteId === dest.id ? (
                        <div className="flex items-center gap-2">
                          <span className="text-[12px] text-rose-400">Confirm?</span>
                          <button
                            onClick={handleDelete}
                            disabled={deleting}
                            className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-500/20 text-[12px] font-semibold text-rose-400 hover:bg-rose-500/30 disabled:opacity-50 transition-colors"
                          >
                            {deleting ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
                            Delete
                          </button>
                          <button
                            onClick={() => setDeleteId(null)}
                            className="px-2.5 py-1 rounded-lg text-[12px] text-slate-500 hover:text-slate-300 transition-colors"
                          >
                            Cancel
                          </button>
                        </div>
                      ) : (
                        <>
                          <button
                            onClick={() => { setEditing(dest); setShowCreate(false); }}
                            className="p-1.5 rounded-lg text-slate-500 hover:text-slate-200 hover:bg-white/[0.06] transition-colors"
                            title="Edit"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => { setDeleteId(dest.id); setActionError(null); }}
                            className="p-1.5 rounded-lg text-slate-500 hover:text-rose-400 hover:bg-rose-500/10 transition-colors"
                            title="Delete"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
