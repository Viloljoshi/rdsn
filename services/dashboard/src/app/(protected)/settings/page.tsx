'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { apiFetch, fetcher } from '@/lib/api-client';

interface WebhookUrlResponse {
  webhook_url: string;
}

export default function SettingsPage() {
  const { logout } = useAuth();
  const router = useRouter();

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

  return (
    <div className="max-w-xl">
      <h1 className="text-2xl font-bold text-gray-900 mb-6">Settings</h1>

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
    </div>
  );
}
