'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { RuleBuilder, type RulePayload } from '@/components/RuleBuilder';
import {
  GitBranch, Plus, Pencil, Trash2, Loader2, CheckCircle2, XCircle,
  ChevronUp, ChevronDown, ShieldCheck,
} from 'lucide-react';

interface RoutingRule {
  id: number;
  name: string;
  priority: number;
  destination_id: number;
  profile_id: number | null;
  conditions: { tag: string; value: string | string[] }[];
  enabled: boolean;
  assurance_enabled: boolean;
  assurance_alert_webhook: string | null;
  result_return_enabled: boolean;
  result_return_ae_override: {
    protocol?: 'cstore' | 'dicomweb';
    ae_title?: string;
    host?: string;
    port?: number;
    endpoint_url?: string;
  } | null;
  created_at: string;
}

interface Destination {
  id: number;
  name: string;
}

interface Profile {
  id: number;
  name: string;
}

export default function RoutingRulesPage() {
  const { logout } = useAuth();
  const router = useRouter();

  const [showCreate, setShowCreate] = useState(false);
  const [editing, setEditing] = useState<RoutingRule | null>(null);
  const [deleteId, setDeleteId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [reordering, setReordering] = useState<number | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const { data: rulesData, error: rulesError, isLoading, mutate } = useSWR<{ routing_rules: RoutingRule[] }>(
    '/routing-rules',
    fetcher,
    {
      refreshInterval: 0,
      revalidateOnFocus: true,
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const { data: destData } = useSWR<{ destinations: Destination[] }>('/destinations', fetcher);
  const { data: profData } = useSWR<{ profiles: Profile[] }>('/profiles', fetcher);

  const rules = (rulesData?.routing_rules ?? []).slice().sort((a, b) => a.priority - b.priority);
  const destinations = destData?.destinations ?? [];
  const profiles = profData?.profiles ?? [];

  function flash(msg: string) {
    setSuccessMsg(msg);
    setTimeout(() => setSuccessMsg(null), 3500);
  }

  async function handleCreate(payload: RulePayload) {
    const res = await apiFetch('/routing-rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setShowCreate(false);
    flash('Routing rule created');
  }

  async function handleEdit(payload: RulePayload) {
    if (!editing) return;
    const res = await apiFetch(`/routing-rules/${editing.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setEditing(null);
    flash('Routing rule updated');
  }

  async function handleDelete() {
    if (!deleteId) return;
    setDeleting(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/routing-rules/${deleteId}`, { method: 'DELETE' });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setActionError(j?.error?.message ?? `HTTP ${res.status}`);
        return;
      }
      await mutate();
      setDeleteId(null);
      flash('Routing rule deleted');
    } finally {
      setDeleting(false);
    }
  }

  async function swapPriority(ruleId: number, swapWithId: number) {
    setReordering(ruleId);
    try {
      const res = await apiFetch(`/routing-rules/${ruleId}/priority`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ swap_with_id: swapWithId }),
      });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setActionError(j?.error?.message ?? `HTTP ${res.status}`);
        return;
      }
      await mutate();
    } finally {
      setReordering(null);
    }
  }

  function destName(id: number) {
    return destinations.find((d) => d.id === id)?.name ?? `#${id}`;
  }

  function profileName(id: number | null) {
    if (!id) return 'Strict (default)';
    return profiles.find((p) => p.id === id)?.name ?? `#${id}`;
  }

  return (
    <div>
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-white">Routing Rules</h1>
          <p className="text-[13px] text-slate-500 mt-0.5">
            {rules.length > 0
              ? `${rules.length} rule${rules.length === 1 ? '' : 's'} — evaluated in priority order`
              : 'No routing rules configured'}
          </p>
        </div>
        <button
          onClick={() => { setShowCreate(true); setEditing(null); }}
          className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 text-[13px] font-semibold text-white shadow-lg shadow-indigo-500/20 hover:from-indigo-500 hover:to-violet-500 transition-all"
        >
          <Plus className="h-4 w-4" />
          Add Rule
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
            {editing ? `Edit — ${editing.name}` : 'New Routing Rule'}
          </h2>
          <RuleBuilder
            initial={editing ? {
              name: editing.name,
              priority: editing.priority,
              destination_id: editing.destination_id,
              profile_id: editing.profile_id,
              conditions: editing.conditions as RulePayload['conditions'],
              enabled: editing.enabled,
              assurance_enabled: editing.assurance_enabled,
              assurance_alert_webhook: editing.assurance_alert_webhook,
              result_return_enabled: editing.result_return_enabled,
              result_return_ae_override: editing.result_return_ae_override,
            } : undefined}
            destinations={destinations}
            profiles={profiles}
            onSubmit={editing ? handleEdit : handleCreate}
            onCancel={() => { setShowCreate(false); setEditing(null); }}
            submitLabel={editing ? 'Update' : 'Create'}
          />
        </div>
      )}

      {/* Rules list */}
      <div className="rounded-2xl bg-slate-900/50 border border-white/[0.06] overflow-hidden">
        {isLoading ? (
          <div className="flex items-center justify-center py-16 text-slate-500">
            <Loader2 className="h-5 w-5 animate-spin" />
          </div>
        ) : rulesError ? (
          <div className="px-6 py-8 text-center text-[13px] text-rose-400">
            Failed to load routing rules — {rulesError.message}
          </div>
        ) : rules.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <GitBranch className="h-10 w-10 text-slate-700" />
            <p className="text-[14px] font-medium text-slate-500">No routing rules configured</p>
            <p className="text-[12px] text-slate-600">Add rules to automatically route studies to AI vendors</p>
          </div>
        ) : (
          <table className="w-full">
            <thead>
              <tr className="border-b border-white/[0.06]">
                {['Priority', 'Name', 'Conditions', 'Destination', 'Profile', 'Status', ''].map((h) => (
                  <th key={h} className="px-5 py-3.5 text-left uppercase tracking-[0.1em] text-[11px] font-semibold text-slate-500">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.03]">
              {rules.map((rule, idx) => (
                <tr key={rule.id} className="hover:bg-white/[0.02] transition-colors">
                  {/* Priority + reorder */}
                  <td className="px-5 py-4">
                    <div className="flex items-center gap-1">
                      <span className="text-[13px] font-mono text-slate-300 w-8">{rule.priority}</span>
                      <div className="flex flex-col">
                        <button
                          disabled={idx === 0 || reordering === rule.id}
                          onClick={() => swapPriority(rule.id, rules[idx - 1].id)}
                          className="p-0.5 text-slate-600 hover:text-slate-300 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                          title="Move up"
                        >
                          {reordering === rule.id ? <Loader2 className="h-3 w-3 animate-spin" /> : <ChevronUp className="h-3 w-3" />}
                        </button>
                        <button
                          disabled={idx === rules.length - 1 || reordering === rule.id}
                          onClick={() => swapPriority(rule.id, rules[idx + 1].id)}
                          className="p-0.5 text-slate-600 hover:text-slate-300 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                          title="Move down"
                        >
                          <ChevronDown className="h-3 w-3" />
                        </button>
                      </div>
                    </div>
                  </td>
                  <td className="px-5 py-4">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span className="text-[13px] font-medium text-white">{rule.name}</span>
                      {rule.assurance_enabled && (
                        <span title="PHI Assurance Gate enabled" className="flex-shrink-0">
                          <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                        </span>
                      )}
                      {rule.result_return_enabled && (
                        <span className="rounded-md bg-emerald-500/10 border border-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-400">→ PACS</span>
                      )}
                      {!rule.result_return_enabled && (
                        <span className="rounded-md bg-slate-800 border border-white/[0.06] px-1.5 py-0.5 text-[10px] font-semibold text-slate-500">results off</span>
                      )}
                    </div>
                  </td>
                  <td className="px-5 py-4">
                    {rule.conditions.length === 0 ? (
                      <span className="text-[12px] italic text-slate-500">Match all</span>
                    ) : (
                      <div className="flex flex-wrap gap-1">
                        {rule.conditions.flatMap((c, i) =>
                          Array.isArray(c.value)
                            ? c.value.map((v, j) => (
                                <span
                                  key={`${i}-${j}`}
                                  className="rounded-md bg-white/[0.05] px-2 py-0.5 text-[11px] font-mono text-slate-300"
                                >
                                  {c.tag}={v}
                                </span>
                              ))
                            : (
                                <span
                                  key={i}
                                  className="rounded-md bg-white/[0.05] px-2 py-0.5 text-[11px] font-mono text-slate-300"
                                >
                                  {c.tag}={c.value}
                                </span>
                              ),
                        )}
                      </div>
                    )}
                  </td>
                  <td className="px-5 py-4 text-[13px] text-slate-300">{destName(rule.destination_id)}</td>
                  <td className="px-5 py-4 text-[12px] text-slate-400">{profileName(rule.profile_id)}</td>
                  <td className="px-5 py-4">
                    {rule.enabled ? (
                      <span className="flex items-center gap-1.5 text-[12px] text-emerald-400">
                        <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                        On
                      </span>
                    ) : (
                      <span className="flex items-center gap-1.5 text-[12px] text-slate-500">
                        <span className="h-1.5 w-1.5 rounded-full bg-slate-600" />
                        Off
                      </span>
                    )}
                  </td>
                  <td className="px-5 py-4">
                    <div className="flex items-center gap-2 justify-end">
                      {deleteId === rule.id ? (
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
                            onClick={() => { setEditing(rule); setShowCreate(false); }}
                            className="p-1.5 rounded-lg text-slate-500 hover:text-slate-200 hover:bg-white/[0.06] transition-colors"
                            title="Edit"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => { setDeleteId(rule.id); setActionError(null); }}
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
