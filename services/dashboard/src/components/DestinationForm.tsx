'use client';

import { useState } from 'react';
import { Loader2 } from 'lucide-react';

export type AuthType = 'none' | 'api_key' | 'bearer_token';
export type Protocol = 'dicomweb' | 'cstore';
export type ReturnMethod = 'none' | 'dicom_cstore' | 'webhook' | 'poll';
export type ResultFormat = 'auto' | 'dicom_sr' | 'dicom_gsps' | 'dicom_seg' | 'json';

export interface DestinationPayload {
  name: string;
  protocol: Protocol;
  // cstore fields
  ae_title?: string | null;
  host?: string | null;
  port?: number | null;
  // dicomweb fields
  endpoint_url?: string | null;
  auth_type?: AuthType | null;
  auth_credentials?: string | null;
  // shared
  tls_required: boolean;
  enabled: boolean;
  // result config
  return_method: ReturnMethod;
  expected_result_format: ResultFormat;
  result_timeout_hours: number;
  webhook_secret?: string | null;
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

const RETURN_METHOD_LABELS: Record<ReturnMethod, string> = {
  none: 'None',
  dicom_cstore: 'DICOM C-STORE',
  webhook: 'Webhook',
  poll: 'Poll',
};

const RESULT_FORMAT_LABELS: Record<ResultFormat, string> = {
  auto: 'Auto-detect',
  dicom_sr: 'DICOM SR',
  dicom_gsps: 'DICOM GSPS',
  dicom_seg: 'DICOM SEG',
  json: 'JSON',
};

export function DestinationForm({ initial, onSubmit, onCancel, submitLabel = 'Save' }: DestinationFormProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [protocol, setProtocol] = useState<Protocol>(initial?.protocol ?? 'dicomweb');

  // cstore fields
  const [aeTitle, setAeTitle] = useState(initial?.ae_title ?? '');
  const [host, setHost] = useState(initial?.host ?? '');
  const [port, setPort] = useState<number | ''>(initial?.port ?? 11112);

  // dicomweb fields
  const [endpointUrl, setEndpointUrl] = useState(initial?.endpoint_url ?? '');
  const [authType, setAuthType] = useState<AuthType>(initial?.auth_type ?? 'none');
  const [credentialValue, setCredentialValue] = useState('');

  // shared
  const [tlsRequired, setTlsRequired] = useState(initial?.tls_required ?? true);
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);

  // result config
  const [returnMethod, setReturnMethod] = useState<ReturnMethod>(initial?.return_method ?? 'none');
  const [resultFormat, setResultFormat] = useState<ResultFormat>(initial?.expected_result_format ?? 'auto');
  const [resultTimeoutHours, setResultTimeoutHours] = useState<number | ''>(initial?.result_timeout_hours ?? 24);
  const [webhookSecret, setWebhookSecret] = useState('');

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isCstore = protocol === 'cstore';
  const isWebProtocol = protocol === 'dicomweb';
  const isEditMode = !!initial;

  function buildCredentials(): string | null {
    if (!isWebProtocol) return null;
    if (authType === 'none') return null;
    return credentialValue || null;
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);

    if (!name.trim()) { setError('Name is required'); return; }

    if (isCstore) {
      const ae = (typeof aeTitle === 'string' ? aeTitle : '').trim();
      if (!ae) { setError('AE Title is required'); return; }
      if (ae.length > 16) { setError('AE Title must be 16 characters or fewer'); return; }
      if (/\s/.test(ae)) { setError('AE Title must not contain spaces'); return; }
      if (!host || !(typeof host === 'string' ? host : '').trim()) { setError('Host is required'); return; }
      if (port === '' || port === null || port === undefined) { setError('Port is required'); return; }
      const portNum = Number(port);
      if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
        setError('Port must be between 1 and 65535'); return;
      }
    }

    if (isWebProtocol) {
      const url = endpointUrl.trim();
      if (!url) { setError('Endpoint URL is required'); return; }
      if (!url.startsWith('https://')) { setError('Endpoint URL must start with https://'); return; }
    }

    setSubmitting(true);
    try {
      const payload: DestinationPayload = {
        name: name.trim(),
        protocol,
        tls_required: tlsRequired,
        enabled,
        return_method: returnMethod,
        expected_result_format: resultFormat,
        result_timeout_hours: resultTimeoutHours === '' ? 24 : Number(resultTimeoutHours),
      };

      if (isCstore) {
        payload.ae_title = (typeof aeTitle === 'string' ? aeTitle : '').trim();
        payload.host = (typeof host === 'string' ? host : '').trim();
        payload.port = Number(port);
      } else {
        payload.endpoint_url = endpointUrl.trim();
        payload.auth_type = authType;
        payload.auth_credentials = buildCredentials();
      }

      if (returnMethod === 'webhook') {
        payload.webhook_secret = webhookSecret || null;
      }

      await onSubmit(payload);
    } catch (err: unknown) {
      if (err instanceof Error) {
        setError(err.message);
      } else {
        setError('Failed to save destination');
      }
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls = 'w-full rounded-xl bg-white border border-slate-300 px-4 py-2.5 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet-500/30';
  const selectCls = `${inputCls} cursor-pointer`;
  const labelCls = 'block text-[12px] font-medium text-slate-600 mb-1.5';

  function Toggle({ checked, onChange, testId }: { checked: boolean; onChange: () => void; testId: string }) {
    return (
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        onClick={onChange}
        data-testid={testId}
        className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${checked ? 'bg-violet-600' : 'bg-slate-200'}`}
      >
        <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-4' : 'translate-x-0.5'}`} />
      </button>
    );
  }

  return (
    <form onSubmit={handleSubmit} data-testid="destination-form" className="space-y-4">
      {error && (
        <div data-testid="form-error" className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-2.5 text-[13px] text-rose-700">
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
          <option value="cstore">DICOM C-STORE</option>
        </select>
      </div>

      {/* C-STORE fields */}
      {isCstore && (
        <>
          <div>
            <label className={labelCls}>AE Title <span className="text-slate-500">(max 16 chars, no spaces)</span></label>
            <input
              className={inputCls}
              placeholder="e.g. VENDOR_AI"
              value={typeof aeTitle === 'string' ? aeTitle : ''}
              onChange={(e) => setAeTitle(e.target.value)}
              data-testid="dest-ae-title"
              maxLength={16}
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className={labelCls}>Host</label>
              <input
                className={inputCls}
                placeholder="e.g. pacs.vendor.com"
                value={typeof host === 'string' ? host : ''}
                onChange={(e) => setHost(e.target.value)}
                data-testid="dest-host"
              />
            </div>

            <div>
              <label className={labelCls}>Port</label>
              <input
                type="number"
                min={1}
                max={65535}
                className={inputCls}
                value={port}
                onChange={(e) => setPort(e.target.value === '' ? '' : Number(e.target.value))}
                data-testid="dest-port"
              />
            </div>
          </div>
        </>
      )}

      {/* DICOMweb / REST fields */}
      {isWebProtocol && (
        <>
          <div>
            <label className={labelCls}>Endpoint URL <span className="text-slate-500">(HTTPS required)</span></label>
            <input
              className={inputCls}
              placeholder="https://api.vendor.com/dicom/studies"
              value={endpointUrl}
              onChange={(e) => setEndpointUrl(e.target.value)}
              data-testid="dest-endpoint"
            />
          </div>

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

          {authType === 'api_key' && (
            <div>
              <label className={labelCls}>API Key</label>
              <input
                className={inputCls}
                type="password"
                placeholder={isEditMode ? '••••••••  (leave blank to keep current)' : 'Enter API key'}
                value={credentialValue}
                onChange={(e) => setCredentialValue(e.target.value)}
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
                placeholder={isEditMode ? '••••••••  (leave blank to keep current)' : 'Enter bearer token'}
                value={credentialValue}
                onChange={(e) => setCredentialValue(e.target.value)}
                data-testid="dest-bearer-token"
                autoComplete="new-password"
              />
            </div>
          )}
        </>
      )}

      {/* TLS toggle — all protocols */}
      <div className="flex items-center gap-3">
        <Toggle checked={tlsRequired} onChange={() => setTlsRequired((v) => !v)} testId="dest-tls-toggle" />
        <span className="text-[13px] text-slate-600">Require TLS</span>
      </div>

      {/* Result Config section — all protocols */}
      <div className="pt-2 border-t border-slate-200 space-y-4">
        <p className="text-[12px] font-semibold text-slate-500 uppercase tracking-[0.08em]">Result Configuration</p>

        <div>
          <label className={labelCls}>Return Method</label>
          <select
            className={selectCls}
            value={returnMethod}
            onChange={(e) => setReturnMethod(e.target.value as ReturnMethod)}
            data-testid="dest-return-method"
          >
            {(Object.keys(RETURN_METHOD_LABELS) as ReturnMethod[]).map((m) => (
              <option key={m} value={m}>{RETURN_METHOD_LABELS[m]}</option>
            ))}
          </select>
        </div>

        {returnMethod === 'webhook' && (
          <div>
            <label className={labelCls}>Webhook Secret</label>
            <input
              className={inputCls}
              type="password"
              placeholder={
                isEditMode && initial?.webhook_secret === '**REDACTED**'
                  ? 'REDACTED (leave blank to keep)'
                  : 'Enter webhook secret'
              }
              value={webhookSecret}
              onChange={(e) => setWebhookSecret(e.target.value)}
              data-testid="dest-webhook-secret"
              autoComplete="new-password"
            />
          </div>
        )}

        <div>
          <label className={labelCls}>Expected Result Format</label>
          <select
            className={selectCls}
            value={resultFormat}
            onChange={(e) => setResultFormat(e.target.value as ResultFormat)}
            data-testid="dest-result-format"
          >
            {(Object.keys(RESULT_FORMAT_LABELS) as ResultFormat[]).map((f) => (
              <option key={f} value={f}>{RESULT_FORMAT_LABELS[f]}</option>
            ))}
          </select>
        </div>

        <div>
          <label className={labelCls}>Result Timeout <span className="text-slate-500">(hours)</span></label>
          <input
            type="number"
            min={1}
            className={inputCls}
            value={resultTimeoutHours}
            onChange={(e) => setResultTimeoutHours(e.target.value === '' ? '' : Number(e.target.value))}
            data-testid="dest-result-timeout"
          />
        </div>
      </div>

      {/* Active toggle */}
      <div className="flex items-center gap-3">
        <Toggle checked={enabled} onChange={() => setEnabled((v) => !v)} testId="dest-active-toggle" />
        <span className="text-[13px] text-slate-600">Active</span>
      </div>

      {/* Actions */}
      <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-2 sm:gap-3 pt-2">
        <button
          type="button"
          onClick={onCancel}
          className="w-full sm:w-auto px-4 py-2.5 rounded-xl text-[13px] font-medium text-slate-600 hover:text-slate-900 transition-colors"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={submitting}
          className="w-full sm:w-auto flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 text-[13px] font-semibold text-white shadow-md shadow-violet-500/20 hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50 transition-all"
        >
          {submitting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          {submitLabel}
        </button>
      </div>
    </form>
  );
}
