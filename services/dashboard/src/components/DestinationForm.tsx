'use client';

import { useState } from 'react';
import { Loader2 } from 'lucide-react';

export type AuthType = 'none' | 'api_key' | 'bearer_token';
export type Protocol = 'dicomweb' | 'rest' | 'c_store';

export interface DestinationPayload {
  name: string;
  protocol: Protocol;
  endpoint_url: string;
  auth_type: AuthType;
  auth_credentials: Record<string, string> | null;
  is_active: boolean;
}

interface DestinationFormProps {
  initial?: Partial<DestinationPayload>;
  onSubmit: (payload: DestinationPayload) => Promise<void>;
  onCancel: () => void;
  submitLabel?: string;
}

const AUTH_TYPE_LABELS: Record<AuthType, string> = {
  none: 'None',
  api_key: 'API Key',
  bearer_token: 'Bearer Token',
};

export function DestinationForm({ initial, onSubmit, onCancel, submitLabel = 'Save' }: DestinationFormProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [protocol, setProtocol] = useState<Protocol>(initial?.protocol ?? 'dicomweb');
  const [endpointUrl, setEndpointUrl] = useState(initial?.endpoint_url ?? '');
  const [authType, setAuthType] = useState<AuthType>(initial?.auth_type ?? 'none');
  const [apiKey, setApiKey] = useState('');
  const [bearerToken, setBearerToken] = useState('');
  const [isActive, setIsActive] = useState(initial?.is_active ?? true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function buildCredentials(): Record<string, string> | null {
    if (authType === 'api_key' && apiKey) return { api_key: apiKey };
    if (authType === 'bearer_token' && bearerToken) return { token: bearerToken };
    return null;
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    if (!name.trim()) { setError('Name is required'); return; }
    if (!endpointUrl.trim()) { setError('Endpoint URL is required'); return; }

    setSubmitting(true);
    try {
      await onSubmit({
        name: name.trim(),
        protocol,
        endpoint_url: endpointUrl.trim(),
        auth_type: authType,
        auth_credentials: buildCredentials(),
        is_active: isActive,
      });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save destination');
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls = 'w-full rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] text-white placeholder:text-slate-500 focus:outline-none focus:ring-1 focus:ring-indigo-500/60';
  const selectCls = `${inputCls} cursor-pointer`;
  const labelCls = 'block text-[12px] font-medium text-slate-400 mb-1.5';

  return (
    <form onSubmit={handleSubmit} data-testid="destination-form" className="space-y-4">
      {error && (
        <div className="rounded-lg bg-rose-500/10 border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-400">
          {error}
        </div>
      )}

      {/* Name */}
      <div>
        <label className={labelCls}>Name</label>
        <input
          className={inputCls}
          placeholder="e.g. Acme AI — Lung Nodule"
          value={name}
          onChange={(e) => setName(e.target.value)}
          data-testid="dest-name"
          required
        />
      </div>

      {/* Protocol */}
      <div>
        <label className={labelCls}>Protocol</label>
        <select
          className={selectCls}
          value={protocol}
          onChange={(e) => setProtocol(e.target.value as Protocol)}
          data-testid="dest-protocol"
        >
          <option value="dicomweb">DICOMweb (STOW-RS)</option>
          <option value="rest">REST API</option>
          <option value="c_store">DICOM C-STORE</option>
        </select>
      </div>

      {/* Endpoint URL */}
      <div>
        <label className={labelCls}>Endpoint URL</label>
        <input
          className={inputCls}
          placeholder="https://api.vendor.com/dicom/studies"
          value={endpointUrl}
          onChange={(e) => setEndpointUrl(e.target.value)}
          data-testid="dest-endpoint"
          required
        />
      </div>

      {/* Auth type */}
      <div>
        <label className={labelCls}>Authentication</label>
        <select
          className={selectCls}
          value={authType}
          onChange={(e) => setAuthType(e.target.value as AuthType)}
          data-testid="dest-auth-type"
        >
          {(Object.keys(AUTH_TYPE_LABELS) as AuthType[]).map((t) => (
            <option key={t} value={t}>{AUTH_TYPE_LABELS[t]}</option>
          ))}
        </select>
      </div>

      {/* Auth credentials — conditional on auth type */}
      {authType === 'api_key' && (
        <div>
          <label className={labelCls}>API Key</label>
          <input
            className={inputCls}
            type="password"
            placeholder={initial?.auth_credentials ? '••••••••  (leave blank to keep current)' : 'Enter API key'}
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            data-testid="dest-api-key"
            autoComplete="new-password"
          />
        </div>
      )}

      {authType === 'bearer_token' && (
        <div>
          <label className={labelCls}>Bearer Token</label>
          <input
            className={inputCls}
            type="password"
            placeholder={initial?.auth_credentials ? '••••••••  (leave blank to keep current)' : 'Enter bearer token'}
            value={bearerToken}
            onChange={(e) => setBearerToken(e.target.value)}
            data-testid="dest-bearer-token"
            autoComplete="new-password"
          />
        </div>
      )}

      {/* Active toggle */}
      <div className="flex items-center gap-3">
        <button
          type="button"
          role="switch"
          aria-checked={isActive}
          onClick={() => setIsActive((v) => !v)}
          data-testid="dest-active-toggle"
          className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${isActive ? 'bg-indigo-600' : 'bg-white/[0.1]'}`}
        >
          <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${isActive ? 'translate-x-4' : 'translate-x-0.5'}`} />
        </button>
        <span className="text-[13px] text-slate-400">Active</span>
      </div>

      {/* Actions */}
      <div className="flex items-center justify-end gap-3 pt-2">
        <button
          type="button"
          onClick={onCancel}
          className="px-4 py-2.5 rounded-xl text-[13px] font-medium text-slate-400 hover:text-slate-200 transition-colors"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={submitting}
          className="flex items-center gap-2 px-5 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 text-[13px] font-semibold text-white shadow-lg shadow-indigo-500/20 hover:from-indigo-500 hover:to-violet-500 disabled:opacity-50 transition-all"
        >
          {submitting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          {submitLabel}
        </button>
      </div>
    </form>
  );
}
