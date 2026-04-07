'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { apiFetch, fetcher } from '@/lib/api-client';
import { Globe, Radio, CheckCircle2, AlertTriangle, XCircle } from 'lucide-react';

interface WebhookUrlResponse {
  webhook_url: string;
}

type AutoSendMode = 'off' | 'same_pacs' | 'custom_pacs';

interface AutoSendConfigResponse {
  mode: AutoSendMode;
  destination_ae: string;
  destination_host: string;
  destination_port: string;
}

export default function SettingsPage() {
  const { logout } = useAuth();
  const router = useRouter();

  // ── Webhook URL section ──────────────────────────────────────────────────
  const { data, error, isLoading, mutate } = useSWR<WebhookUrlResponse>(
    '/config/webhook-url',
    fetcher,
    {
      onError: (err) => {
        if (err?.status === 401) {
          logout();
          router.replace('/login');
        }
      },
    },
  );

  const [editValue, setEditValue] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState(false);

  const currentUrl = data?.webhook_url ?? '';
  const inputValue = editValue ?? currentUrl;

  async function handleSave() {
    setSaving(true);
    setSaveError(null);
    setSaveSuccess(false);
    try {
      const res = await apiFetch('/config/webhook-url', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ webhook_url: inputValue }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        setSaveError(body?.detail ?? `Save failed (${res.status})`);
      } else {
        setSaveSuccess(true);
        setEditValue(null);
        mutate();
        setTimeout(() => setSaveSuccess(false), 3000);
      }
    } catch (err) {
      setSaveError(String(err));
    } finally {
      setSaving(false);
    }
  }

  // ── Auto-send config section ─────────────────────────────────────────────
  const {
    data: autoSendData,
    error: autoSendError,
    isLoading: autoSendLoading,
    mutate: autoSendMutate,
  } = useSWR<AutoSendConfigResponse>('/config/auto-send', fetcher, {
    onError: (err) => {
      if (err?.status === 401) {
        logout();
        router.replace('/login');
      }
    },
  });

  const defaultAutoSend: AutoSendConfigResponse = {
    mode: 'off',
    destination_ae: '',
    destination_host: '',
    destination_port: '',
  };

  const loadedAutoSend = autoSendData ?? defaultAutoSend;

  const [autoSendEdit, setAutoSendEdit] = useState<AutoSendConfigResponse | null>(null);
  const [autoSendSaving, setAutoSendSaving] = useState(false);
  const [autoSendSaveError, setAutoSendSaveError] = useState<string | null>(null);
  const [autoSendSaveSuccess, setAutoSendSaveSuccess] = useState(false);

  const autoSendCurrent = autoSendEdit ?? loadedAutoSend;

  function isAutoSendDirty(): boolean {
    if (!autoSendEdit) return false;
    return (
      autoSendEdit.mode !== loadedAutoSend.mode ||
      autoSendEdit.destination_ae !== loadedAutoSend.destination_ae ||
      autoSendEdit.destination_host !== loadedAutoSend.destination_host ||
      autoSendEdit.destination_port !== loadedAutoSend.destination_port
    );
  }

  function updateAutoSendField<K extends keyof AutoSendConfigResponse>(
    key: K,
    value: AutoSendConfigResponse[K],
  ) {
    setAutoSendEdit((prev) => ({
      ...(prev ?? loadedAutoSend),
      [key]: value,
    }));
  }

  async function handleAutoSendSave() {
    setAutoSendSaving(true);
    setAutoSendSaveError(null);
    setAutoSendSaveSuccess(false);
    try {
      const res = await apiFetch('/config/auto-send', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(autoSendCurrent),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        setAutoSendSaveError(body?.detail ?? `Save failed (${res.status})`);
      } else {
        setAutoSendSaveSuccess(true);
        setAutoSendEdit(null);
        autoSendMutate();
        setTimeout(() => setAutoSendSaveSuccess(false), 3000);
      }
    } catch (err) {
      setAutoSendSaveError(String(err));
    } finally {
      setAutoSendSaving(false);
    }
  }

  const MODE_OPTIONS: { value: AutoSendMode; label: string; desc: string }[] = [
    { value: 'off',         label: 'Disabled',                desc: 'Anonymised studies remain in queue until manually retrieved' },
    { value: 'same_pacs',   label: 'Send to source PACS',     desc: 'Automatically deliver back to the originating PACS' },
    { value: 'custom_pacs', label: 'Send to custom destination', desc: 'Route to a specific AE Title and host' },
  ];

  return (
    <div className="max-w-2xl">
      <h1 className="text-xl font-bold text-white mb-1">Settings</h1>
      <p className="text-[13px] text-slate-500 mb-8">Configure system integrations and delivery behaviour.</p>

      {/* ── Webhook URL card ── */}
      <div className="rounded-2xl bg-gradient-to-br from-slate-900/80 to-slate-800/40 border border-white/[0.06] p-6 backdrop-blur-sm">
        <div className="flex items-center gap-3 mb-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/[0.1] ring-1 ring-inset ring-indigo-500/20">
            <Globe className="h-4 w-4 text-indigo-400" />
          </div>
          <div>
            <h2 className="text-[14px] font-semibold text-white">Webhook URL</h2>
            <p className="text-[11px] text-slate-500">PACS Simulator status event delivery endpoint</p>
          </div>
        </div>

        <p className="text-[13px] text-slate-400 mb-5 leading-relaxed">
          Backend services POST study status events to this URL. Changes take
          effect immediately and persist across restarts.
        </p>

        {/* Toasts */}
        {error && error?.status !== 401 && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-amber-500/[0.08] border border-amber-500/20 px-4 py-2.5 text-[13px] text-amber-300">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" /> Unable to load current URL — retrying...
          </div>
        )}
        {saveError && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-300">
            <XCircle className="h-4 w-4 flex-shrink-0" /> {saveError}
          </div>
        )}
        {saveSuccess && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-2.5 text-[13px] text-emerald-300">
            <CheckCircle2 className="h-4 w-4 flex-shrink-0" /> Webhook URL updated successfully.
          </div>
        )}

        <div className="flex gap-2.5">
          <input
            type="url"
            className="flex-1 rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
            placeholder={isLoading ? 'Loading...' : 'http://pacs-simulator:3002/api/webhook'}
            value={inputValue}
            onChange={(e) => setEditValue(e.target.value)}
            disabled={isLoading || saving}
          />
          <button
            onClick={handleSave}
            disabled={saving || isLoading || inputValue === currentUrl}
            className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[13px] font-semibold transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:opacity-30 disabled:shadow-none disabled:cursor-not-allowed"
          >
            {saving ? 'Saving...' : 'Save'}
          </button>
        </div>

        {!isLoading && currentUrl && (
          <p className="mt-3 text-[11px] text-slate-600 font-mono truncate">
            Current: {currentUrl}
          </p>
        )}
        {!isLoading && !currentUrl && !error && (
          <p className="mt-3 text-[11px] text-amber-500/70">
            No webhook URL configured — status events will not be delivered.
          </p>
        )}
      </div>

      {/* ── Auto-send config card ── */}
      <div className="rounded-2xl bg-gradient-to-br from-slate-900/80 to-slate-800/40 border border-white/[0.06] p-6 backdrop-blur-sm mt-5">
        <div className="flex items-center gap-3 mb-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-500/[0.1] ring-1 ring-inset ring-violet-500/20">
            <Radio className="h-4 w-4 text-violet-400" />
          </div>
          <div>
            <h2 className="text-[14px] font-semibold text-white">Auto-Send After Anonymisation</h2>
            <p className="text-[11px] text-slate-500">Automatic C-STORE delivery configuration</p>
          </div>
        </div>

        <p className="text-[13px] text-slate-400 mb-5 leading-relaxed">
          When enabled, anonymised studies are automatically delivered via C-STORE
          after anonymisation completes.
        </p>

        {/* Toasts */}
        {autoSendError && autoSendError?.status !== 401 && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-amber-500/[0.08] border border-amber-500/20 px-4 py-2.5 text-[13px] text-amber-300">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" /> Unable to load auto-send config — retrying...
          </div>
        )}
        {autoSendSaveError && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-300">
            <XCircle className="h-4 w-4 flex-shrink-0" /> {autoSendSaveError}
          </div>
        )}
        {autoSendSaveSuccess && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-emerald-500/[0.08] border border-emerald-500/20 px-4 py-2.5 text-[13px] text-emerald-300">
            <CheckCircle2 className="h-4 w-4 flex-shrink-0" /> Auto-send configuration updated successfully.
          </div>
        )}

        {/* Mode selector — premium radio cards */}
        <div className="flex flex-col gap-2.5 mb-5">
          {MODE_OPTIONS.map(({ value, label, desc }) => {
            const selected = autoSendCurrent.mode === value;
            return (
              <label
                key={value}
                className={`flex items-start gap-3 rounded-xl px-4 py-3 cursor-pointer transition-all duration-200 border ${
                  selected
                    ? 'bg-indigo-500/[0.06] border-indigo-500/25 ring-1 ring-inset ring-indigo-500/20'
                    : 'bg-white/[0.02] border-white/[0.06] hover:bg-white/[0.04]'
                }`}
              >
                <input
                  type="radio"
                  name="auto-send-mode"
                  value={value}
                  checked={selected}
                  onChange={() => updateAutoSendField('mode', value)}
                  disabled={autoSendLoading || autoSendSaving}
                  className="mt-0.5 accent-indigo-500"
                />
                <div>
                  <span className={`text-[13px] font-medium ${selected ? 'text-white' : 'text-slate-300'}`}>{label}</span>
                  <span className="block text-[11px] text-slate-500 mt-0.5">{desc}</span>
                </div>
              </label>
            );
          })}
        </div>

        {/* Custom PACS destination fields */}
        {autoSendCurrent.mode === 'custom_pacs' && (
          <div className="flex flex-col gap-3.5 mb-5 ml-4 pl-4 border-l-2 border-indigo-500/20">
            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                AE Title
              </label>
              <input
                type="text"
                className="w-full rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                placeholder="DEST_AE"
                value={autoSendCurrent.destination_ae}
                onChange={(e) => updateAutoSendField('destination_ae', e.target.value)}
                disabled={autoSendLoading || autoSendSaving}
              />
            </div>
            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                Host
              </label>
              <input
                type="text"
                className="w-full rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                placeholder="192.168.1.100"
                value={autoSendCurrent.destination_host}
                onChange={(e) => updateAutoSendField('destination_host', e.target.value)}
                disabled={autoSendLoading || autoSendSaving}
              />
            </div>
            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                Port
              </label>
              <input
                type="number"
                className="w-full rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                placeholder="11112"
                value={autoSendCurrent.destination_port}
                onChange={(e) => updateAutoSendField('destination_port', e.target.value)}
                disabled={autoSendLoading || autoSendSaving}
              />
            </div>
          </div>
        )}

        <div className="flex justify-end">
          <button
            onClick={handleAutoSendSave}
            disabled={autoSendSaving || autoSendLoading || !isAutoSendDirty()}
            className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[13px] font-semibold transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:opacity-30 disabled:shadow-none disabled:cursor-not-allowed"
          >
            {autoSendSaving ? 'Saving...' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  );
}
