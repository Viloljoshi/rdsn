'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { apiFetch, fetcher } from '@/lib/api-client';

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

  return (
    <div className="max-w-xl">
      <h1 className="text-2xl font-bold text-gray-900 mb-6">Settings</h1>

      {/* ── Webhook URL card ── */}
      <div className="bg-white rounded-xl border border-gray-200 p-6">
        <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wide mb-1">
          PACS Simulator Webhook URL
        </h2>
        <p className="text-sm text-gray-500 mb-4">
          Backend services POST study status events to this URL. Changes take
          effect immediately and persist across restarts.
        </p>

        {error && error?.status !== 401 && (
          <div className="mb-4 rounded-lg bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800">
            Unable to load current URL — retrying…
          </div>
        )}

        {saveError && (
          <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-800">
            {saveError}
          </div>
        )}

        {saveSuccess && (
          <div className="mb-4 rounded-lg bg-green-50 border border-green-200 px-4 py-3 text-sm text-green-800">
            Webhook URL updated successfully.
          </div>
        )}

        <div className="flex gap-2">
          <input
            type="url"
            className="flex-1 rounded-lg border border-gray-300 px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:bg-gray-50 disabled:text-gray-400"
            placeholder={isLoading ? 'Loading…' : 'http://pacs-simulator:3002/api/webhook'}
            value={inputValue}
            onChange={(e) => setEditValue(e.target.value)}
            disabled={isLoading || saving}
          />
          <button
            onClick={handleSave}
            disabled={saving || isLoading || inputValue === currentUrl}
            className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {saving ? 'Saving…' : 'Save'}
          </button>
        </div>

        {!isLoading && currentUrl && (
          <p className="mt-2 text-xs text-gray-400 font-mono truncate">
            Current: {currentUrl}
          </p>
        )}
        {!isLoading && !currentUrl && !error && (
          <p className="mt-2 text-xs text-amber-500">
            No webhook URL configured — status events will not be delivered.
          </p>
        )}
      </div>

      {/* ── Auto-send config card ── */}
      <div className="bg-white rounded-xl border border-gray-200 p-6 mt-6">
        <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wide mb-1">
          Auto-Send After Anonymisation
        </h2>
        <p className="text-sm text-gray-500 mb-4">
          When enabled, anonymised studies are automatically delivered via C-STORE
          after anonymisation completes.
        </p>

        {autoSendError && autoSendError?.status !== 401 && (
          <div className="mb-4 rounded-lg bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800">
            Unable to load auto-send config — retrying…
          </div>
        )}

        {autoSendSaveError && (
          <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-800">
            {autoSendSaveError}
          </div>
        )}

        {autoSendSaveSuccess && (
          <div className="mb-4 rounded-lg bg-green-50 border border-green-200 px-4 py-3 text-sm text-green-800">
            Auto-send configuration updated successfully.
          </div>
        )}

        {/* Mode selector */}
        <div className="flex flex-col gap-2 mb-4">
          {(
            [
              { value: 'off', label: 'Disabled' },
              { value: 'same_pacs', label: 'Send to source PACS' },
              { value: 'custom_pacs', label: 'Send to custom destination' },
            ] as { value: AutoSendMode; label: string }[]
          ).map(({ value, label }) => (
            <label
              key={value}
              className="flex items-center gap-2 text-sm text-gray-700 cursor-pointer"
            >
              <input
                type="radio"
                name="auto-send-mode"
                value={value}
                checked={autoSendCurrent.mode === value}
                onChange={() => updateAutoSendField('mode', value)}
                disabled={autoSendLoading || autoSendSaving}
                className="accent-blue-600"
              />
              {label}
            </label>
          ))}
        </div>

        {/* Custom PACS destination fields — only shown when mode is custom_pacs */}
        {autoSendCurrent.mode === 'custom_pacs' && (
          <div className="flex flex-col gap-3 mb-4 pl-5 border-l-2 border-gray-200">
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">
                AE Title
              </label>
              <input
                type="text"
                className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:bg-gray-50 disabled:text-gray-400"
                placeholder="DEST_AE"
                value={autoSendCurrent.destination_ae}
                onChange={(e) => updateAutoSendField('destination_ae', e.target.value)}
                disabled={autoSendLoading || autoSendSaving}
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">
                Host
              </label>
              <input
                type="text"
                className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:bg-gray-50 disabled:text-gray-400"
                placeholder="192.168.1.100"
                value={autoSendCurrent.destination_host}
                onChange={(e) => updateAutoSendField('destination_host', e.target.value)}
                disabled={autoSendLoading || autoSendSaving}
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">
                Port
              </label>
              <input
                type="number"
                className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:bg-gray-50 disabled:text-gray-400"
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
            className="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {autoSendSaving ? 'Saving…' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  );
}
