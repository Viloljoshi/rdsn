'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { apiFetch, fetcher } from '@/lib/api-client';
import {
  Globe,
  Radio,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Info,
  Server,
  Shield,
} from 'lucide-react';

interface WebhookUrlResponse {
  webhook_url: string;
}

type AutoSendMode = 'off' | 'same_pacs' | 'custom_pacs';
type AutoSendProtocol = 'cstore' | 'dicomweb';

interface AutoSendConfigResponse {
  mode: AutoSendMode;
  protocol: AutoSendProtocol;
  destination_ae: string;
  destination_host: string;
  destination_port: string;
  destination_url: string;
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
    protocol: 'cstore',
    destination_ae: '',
    destination_host: '',
    destination_port: '',
    destination_url: '',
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
      autoSendEdit.protocol !== loadedAutoSend.protocol ||
      autoSendEdit.destination_ae !== loadedAutoSend.destination_ae ||
      autoSendEdit.destination_host !== loadedAutoSend.destination_host ||
      autoSendEdit.destination_port !== loadedAutoSend.destination_port ||
      autoSendEdit.destination_url !== loadedAutoSend.destination_url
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

  const MODE_OPTIONS: { value: AutoSendMode; label: string; desc: string; icon: string }[] = [
    { value: 'off',         label: 'Disabled',                   desc: 'Anonymised studies remain in queue until manually retrieved.',              icon: '\u23F8' },
    { value: 'same_pacs',   label: 'Send to Source PACS',        desc: 'Automatically deliver back to the originating PACS node via C-STORE.',     icon: '\u21A9' },
    { value: 'custom_pacs', label: 'Send to Custom Destination', desc: 'Route anonymised studies to a specific AE Title, host, and port.',         icon: '\u2192' },
  ];

  return (
    <div className="max-w-2xl">
      {/* Page Header */}
      <div className="mb-8">
        <h1 className="text-xl font-bold text-white">Configuration</h1>
        <p className="text-[13px] text-slate-500 mt-1 max-w-lg">
          Manage system integrations, delivery behaviour, and DICOM routing rules.
          Changes take effect immediately and persist across service restarts.
        </p>
      </div>

      {/* ── Section 1: Webhook Configuration ── */}
      <div className="enterprise-card bg-gradient-to-br from-slate-900/80 to-slate-800/40 p-6">
        <div className="flex items-center gap-3 mb-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/[0.1] ring-1 ring-inset ring-indigo-500/20">
            <Globe className="h-4 w-4 text-indigo-400" />
          </div>
          <div>
            <h2 className="text-[14px] font-semibold text-white">Webhook Endpoint</h2>
            <p className="text-[11px] text-slate-500">Status event delivery URL</p>
          </div>
        </div>

        <p className="text-[13px] text-slate-400 mb-5 leading-relaxed">
          Backend services POST study status events to this URL when pipeline state changes.
          This is typically the PACS Simulator webhook receiver.
        </p>

        {/* Toasts */}
        {error && error?.status !== 401 && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-amber-500/[0.08] border border-amber-500/20 px-4 py-2.5 text-[13px] text-amber-300">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" />
            <span>Unable to load current webhook URL &mdash; retrying automatically.</span>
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

        {/* Input */}
        <div>
          <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
            Webhook URL
          </label>
          <div className="flex gap-2.5">
            <input
              type="url"
              className="flex-1 rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
              placeholder={isLoading ? 'Loading...' : 'http://pacs-simulator:3002/api/webhook'}
              value={inputValue}
              onChange={(e) => setEditValue(e.target.value)}
              disabled={isLoading || saving}
            />
            <button
              onClick={handleSave}
              disabled={saving || isLoading || inputValue === currentUrl}
              className="px-5 py-2.5 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[13px] font-semibold transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:opacity-30 disabled:shadow-none disabled:cursor-not-allowed"
            >
              {saving ? 'Saving...' : 'Save'}
            </button>
          </div>
          <p className="field-hint mt-2">
            {!isLoading && currentUrl && (
              <>Current: <span className="font-mono text-slate-500">{currentUrl}</span></>
            )}
            {!isLoading && !currentUrl && !error && (
              <span className="text-amber-500/70">
                No webhook URL configured &mdash; status events will not be delivered.
              </span>
            )}
          </p>
        </div>
      </div>

      {/* ── Section 2: Auto-Send Configuration ── */}
      <div className="enterprise-card bg-gradient-to-br from-slate-900/80 to-slate-800/40 p-6 mt-5">
        <div className="flex items-center gap-3 mb-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-500/[0.1] ring-1 ring-inset ring-violet-500/20">
            <Radio className="h-4 w-4 text-violet-400" />
          </div>
          <div>
            <h2 className="text-[14px] font-semibold text-white">Auto-Send After Anonymisation</h2>
            <p className="text-[11px] text-slate-500">Automatic delivery configuration (C-STORE or STOW-RS)</p>
          </div>
        </div>

        <p className="text-[13px] text-slate-400 mb-5 leading-relaxed">
          When enabled, anonymised studies are automatically delivered after the
          anonymisation step completes. Choose the delivery target and protocol below.
        </p>

        {/* Toasts */}
        {autoSendError && autoSendError?.status !== 401 && (
          <div className="mb-4 flex items-center gap-2 rounded-lg bg-amber-500/[0.08] border border-amber-500/20 px-4 py-2.5 text-[13px] text-amber-300">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" /> Unable to load auto-send config &mdash; retrying automatically.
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

        {/* Delivery Mode */}
        <div className="mb-5">
          <p className="section-label mb-3">Delivery Mode</p>
          <div className="flex flex-col gap-2.5">
            {MODE_OPTIONS.map(({ value, label, desc, icon }) => {
              const selected = autoSendCurrent.mode === value;
              return (
                <label
                  key={value}
                  className={`flex items-start gap-3 rounded-lg px-4 py-3.5 cursor-pointer transition-all duration-200 border ${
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
                    className="mt-1 accent-indigo-500"
                  />
                  <div className="flex-1">
                    <div className="flex items-center gap-2">
                      <span className={`text-[13px] font-medium ${selected ? 'text-white' : 'text-slate-300'}`}>
                        {label}
                      </span>
                      {selected && (
                        <span className="text-[9px] font-bold uppercase tracking-wider text-indigo-400 bg-indigo-500/10 px-1.5 py-0.5 rounded">
                          Active
                        </span>
                      )}
                    </div>
                    <span className="block text-[11px] text-slate-500 mt-0.5 leading-relaxed">{desc}</span>
                  </div>
                </label>
              );
            })}
          </div>
        </div>

        {/* Custom PACS destination fields */}
        {autoSendCurrent.mode === 'custom_pacs' && (
          <div className="mb-5 ml-4 pl-5 border-l-2 border-indigo-500/20">
            <p className="section-label mb-3">Custom PACS Destination</p>
            <div className="flex flex-col gap-4">
              {/* Protocol selector */}
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                  Protocol
                </label>
                <select
                  data-testid="auto-send-protocol"
                  className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                  value={autoSendCurrent.protocol}
                  onChange={(e) => updateAutoSendField('protocol', e.target.value as AutoSendProtocol)}
                  disabled={autoSendLoading || autoSendSaving}
                >
                  <option value="cstore">DICOM C-STORE</option>
                  <option value="dicomweb">DICOMweb (STOW-RS)</option>
                </select>
                <p className="field-hint">How anonymised studies are pushed to the destination.</p>
              </div>

              {/* C-STORE fields */}
              {autoSendCurrent.protocol === 'cstore' && (
                <>
                  <div>
                    <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                      AE Title
                    </label>
                    <input
                      type="text"
                      data-testid="auto-send-ae"
                      className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                      placeholder="DEST_AE"
                      value={autoSendCurrent.destination_ae}
                      onChange={(e) => updateAutoSendField('destination_ae', e.target.value)}
                      disabled={autoSendLoading || autoSendSaving}
                    />
                    <p className="field-hint">The Application Entity title of the destination PACS node.</p>
                  </div>
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                        Host Address
                      </label>
                      <input
                        type="text"
                        data-testid="auto-send-host"
                        className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                        placeholder="192.168.1.100"
                        value={autoSendCurrent.destination_host}
                        onChange={(e) => updateAutoSendField('destination_host', e.target.value)}
                        disabled={autoSendLoading || autoSendSaving}
                      />
                      <p className="field-hint">IP address or hostname of the PACS server.</p>
                    </div>
                    <div>
                      <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                        Port Number
                      </label>
                      <input
                        type="number"
                        data-testid="auto-send-port"
                        className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                        placeholder="11112"
                        value={autoSendCurrent.destination_port}
                        onChange={(e) => updateAutoSendField('destination_port', e.target.value)}
                        disabled={autoSendLoading || autoSendSaving}
                      />
                      <p className="field-hint">DICOM port (default: 11112).</p>
                    </div>
                  </div>
                </>
              )}

              {/* DICOMweb STOW-RS field */}
              {autoSendCurrent.protocol === 'dicomweb' && (
                <div>
                  <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">
                    STOW-RS Base URL
                  </label>
                  <input
                    type="url"
                    data-testid="auto-send-url"
                    className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 disabled:opacity-40 transition-all"
                    placeholder="https://pacs.example.com/dicomweb"
                    value={autoSendCurrent.destination_url}
                    onChange={(e) => updateAutoSendField('destination_url', e.target.value)}
                    disabled={autoSendLoading || autoSendSaving}
                  />
                  <p className="field-hint">
                    HTTPS base URL of the DICOMweb endpoint. Studies are POSTed to
                    <span className="font-mono"> {'{url}'}/studies</span> (STOW-RS).
                  </p>
                </div>
              )}
            </div>
          </div>
        )}

        <div className="flex items-center justify-between pt-2 border-t border-white/[0.04]">
          <div className="flex items-start gap-2 text-[11px] text-slate-600 max-w-sm">
            <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
            <p>Configuration changes are applied immediately. No service restart required.</p>
          </div>
          <button
            onClick={handleAutoSendSave}
            disabled={autoSendSaving || autoSendLoading || !isAutoSendDirty()}
            className="px-5 py-2.5 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[13px] font-semibold transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:opacity-30 disabled:shadow-none disabled:cursor-not-allowed"
          >
            {autoSendSaving ? 'Saving...' : 'Save Configuration'}
          </button>
        </div>
      </div>

      {/* ── System Information ── */}
      <div className="enterprise-card p-5 mt-5">
        <div className="flex items-center gap-3 mb-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-500/10 ring-1 ring-inset ring-slate-500/20">
            <Server className="h-3.5 w-3.5 text-slate-400" />
          </div>
          <h2 className="text-[13px] font-semibold text-slate-300">System Information</h2>
        </div>
        <div className="grid grid-cols-2 gap-y-3 gap-x-8 text-[12px]">
          <div className="flex justify-between">
            <span className="text-slate-500">Platform Version</span>
            <span className="font-mono text-slate-300">v2.1.0</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Dashboard</span>
            <span className="font-mono text-slate-300">Next.js 15</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">DICOM Protocol</span>
            <span className="font-mono text-slate-300">C-STORE + STOW-RS</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Encryption</span>
            <span className="font-mono text-slate-300">AES-256-GCM</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Audit Ledger</span>
            <span className="font-mono text-slate-300">Append-only</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Compliance</span>
            <span className="font-mono text-slate-300">HIPAA / GDPR</span>
          </div>
        </div>
      </div>
    </div>
  );
}
