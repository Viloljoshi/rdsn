'use client';

import { useState } from 'react';
import { Plus, Trash2, Loader2 } from 'lucide-react';

export type ConditionTag =
  | 'Modality'
  | 'BodyPartExamined'
  | 'StudyDescription'
  | 'ReferringPhysicianName'
  | 'InstitutionName';

export interface RuleCondition {
  tag: ConditionTag;
  /** Modality conditions use string[] (OR logic); all other tags use string. */
  value: string | string[];
}

export interface RulePayload {
  name: string;
  priority: number;
  destination_id: number | null;
  profile_id: number | null;
  conditions: RuleCondition[];
  enabled: boolean;
  assurance_enabled: boolean;
  assurance_alert_webhook?: string | null;
  result_return_enabled: boolean;
  result_return_ae_override: {
    protocol?: 'cstore' | 'dicomweb';
    ae_title?: string;
    host?: string;
    port?: number;
    endpoint_url?: string;
  } | null;
}

interface Destination {
  id: number;
  name: string;
}

interface Profile {
  id: number;
  name: string;
}

interface RuleBuilderProps {
  initial?: Partial<RulePayload>;
  destinations: Destination[];
  profiles: Profile[];
  onSubmit: (payload: RulePayload) => Promise<void>;
  onCancel: () => void;
  submitLabel?: string;
}

const CONDITION_TAGS: ConditionTag[] = [
  'Modality',
  'BodyPartExamined',
  'StudyDescription',
  'ReferringPhysicianName',
  'InstitutionName',
];

const MODALITY_SUGGESTIONS = ['CT', 'MR', 'PT', 'US', 'DX', 'CR', 'MG', 'NM', 'XA', 'RF'];

export function RuleBuilder({
  initial,
  destinations,
  profiles,
  onSubmit,
  onCancel,
  submitLabel = 'Save',
}: RuleBuilderProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [priority, setPriority] = useState(initial?.priority ?? 10);
  const [destinationId, setDestinationId] = useState<number | null>(initial?.destination_id ?? null);
  const [profileId, setProfileId] = useState<number | null>(initial?.profile_id ?? null);
  const [conditions, setConditions] = useState<RuleCondition[]>(
    (initial?.conditions ?? []).map((c) =>
      c.tag === 'Modality' && typeof c.value === 'string'
        ? { ...c, value: [c.value] }
        : c,
    ),
  );
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [assuranceEnabled, setAssuranceEnabled] = useState(initial?.assurance_enabled ?? false);
  const [assuranceWebhook, setAssuranceWebhook] = useState(initial?.assurance_alert_webhook ?? '');
  const [resultReturnEnabled, setResultReturnEnabled] = useState(initial?.result_return_enabled ?? true);
  const [showResultOverride, setShowResultOverride] = useState(false);
  const [resultProtocol, setResultProtocol] = useState<'cstore' | 'dicomweb'>(
    initial?.result_return_ae_override?.protocol ?? 'cstore',
  );
  const [resultAeTitle, setResultAeTitle] = useState(initial?.result_return_ae_override?.ae_title ?? '');
  const [resultHost, setResultHost] = useState(initial?.result_return_ae_override?.host ?? '');
  const [resultPort, setResultPort] = useState(initial?.result_return_ae_override?.port ?? 11112);
  const [resultEndpointUrl, setResultEndpointUrl] = useState(
    initial?.result_return_ae_override?.endpoint_url ?? '',
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function buildResultOverride(): RulePayload['result_return_ae_override'] {
    if (!resultReturnEnabled) return null;
    if (resultProtocol === 'dicomweb') {
      return resultEndpointUrl
        ? { protocol: 'dicomweb', endpoint_url: resultEndpointUrl }
        : null;
    }
    // cstore
    return resultAeTitle && resultHost
      ? { protocol: 'cstore', ae_title: resultAeTitle, host: resultHost, port: resultPort }
      : null;
  }

  function addCondition() {
    setConditions((prev) => [...prev, { tag: 'Modality', value: [] }]);
  }

  function removeCondition(idx: number) {
    setConditions((prev) => prev.filter((_, i) => i !== idx));
  }

  function updateConditionTag(idx: number, newTag: ConditionTag) {
    setConditions((prev) =>
      prev.map((c, i) => {
        if (i !== idx) return c;
        // Reset value to the correct initial type for the new tag
        const value: string | string[] = newTag === 'Modality' ? [] : '';
        return { ...c, tag: newTag, value };
      }),
    );
  }

  function updateConditionStringValue(idx: number, value: string) {
    setConditions((prev) =>
      prev.map((c, i) => (i === idx ? { ...c, value } : c)),
    );
  }

  function toggleModalityValue(idx: number, modality: string) {
    setConditions((prev) =>
      prev.map((c, i) => {
        if (i !== idx) return c;
        const current = Array.isArray(c.value) ? c.value : [];
        const next = current.includes(modality)
          ? current.filter((v) => v !== modality)
          : [...current, modality];
        return { ...c, value: next };
      }),
    );
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    if (!name.trim()) { setError('Name is required'); return; }
    if (!destinationId) { setError('Destination is required'); return; }
    const emptyCondition = conditions.find((c) =>
      c.tag === 'Modality'
        ? (c.value as string[]).length === 0
        : !(c.value as string).trim(),
    );
    if (emptyCondition) { setError('All conditions must have a value'); return; }

    setSubmitting(true);
    try {
      await onSubmit({
        name: name.trim(),
        priority,
        destination_id: destinationId,
        profile_id: profileId,
        conditions,
        enabled,
        assurance_enabled: assuranceEnabled,
        assurance_alert_webhook: assuranceEnabled && assuranceWebhook.trim() ? assuranceWebhook.trim() : null,
        result_return_enabled: resultReturnEnabled,
        result_return_ae_override: buildResultOverride(),
      });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save rule');
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls = 'w-full rounded-xl bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] text-white placeholder:text-slate-500 focus:outline-none focus:ring-1 focus:ring-indigo-500/60';
  const selectCls = `${inputCls} cursor-pointer`;
  const labelCls = 'block text-[12px] font-medium text-slate-400 mb-1.5';

  return (
    <form onSubmit={handleSubmit} data-testid="rule-builder" className="space-y-4">
      {error && (
        <div className="rounded-lg bg-rose-500/10 border border-rose-500/20 px-4 py-2.5 text-[13px] text-rose-400">
          {error}
        </div>
      )}

      {/* Name */}
      <div>
        <label className={labelCls}>Rule Name</label>
        <input
          className={inputCls}
          placeholder="e.g. CT to Lung AI"
          value={name}
          onChange={(e) => setName(e.target.value)}
          data-testid="rule-name"
          required
        />
      </div>

      {/* Priority */}
      <div>
        <label className={labelCls}>Priority <span className="text-slate-500">(lower = evaluated first)</span></label>
        <input
          type="number"
          min={1}
          className={inputCls}
          value={priority}
          onChange={(e) => setPriority(Number(e.target.value))}
          data-testid="rule-priority"
        />
      </div>

      {/* Destination */}
      <div>
        <label className={labelCls}>Destination</label>
        <select
          className={selectCls}
          value={destinationId ?? ''}
          onChange={(e) => setDestinationId(e.target.value ? Number(e.target.value) : null)}
          data-testid="rule-destination"
          required
        >
          <option value="">— Select destination —</option>
          {destinations.map((d) => (
            <option key={d.id} value={d.id}>{d.name}</option>
          ))}
        </select>
      </div>

      {/* Profile */}
      <div>
        <label className={labelCls}>Anonymisation Profile <span className="text-slate-500">(optional, defaults to Strict)</span></label>
        <select
          className={selectCls}
          value={profileId ?? ''}
          onChange={(e) => setProfileId(e.target.value ? Number(e.target.value) : null)}
          data-testid="rule-profile"
        >
          <option value="">— Use Strict preset —</option>
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>{p.name}</option>
          ))}
        </select>
      </div>

      {/* Conditions */}
      <div>
        <div className="flex items-center justify-between mb-2">
          <label className={`${labelCls} mb-0`}>Match Conditions <span className="text-slate-500">(AND logic — all must match)</span></label>
          <button
            type="button"
            onClick={addCondition}
            className="flex items-center gap-1.5 text-[12px] font-medium text-indigo-400 hover:text-indigo-300 transition-colors"
            data-testid="add-condition"
          >
            <Plus className="h-3.5 w-3.5" />
            Add
          </button>
        </div>

        {conditions.length === 0 && (
          <p className="text-[12px] text-slate-500 italic px-1">
            No conditions — rule matches all studies
          </p>
        )}

        <div className="space-y-3">
          {conditions.map((cond, idx) => (
            <div key={idx} className="space-y-2" data-testid={`condition-row-${idx}`}>
              <div className="flex items-center gap-2">
                <select
                  className="rounded-xl bg-white/[0.04] border border-white/[0.08] px-3 py-2 text-[13px] text-white focus:outline-none focus:ring-1 focus:ring-indigo-500/60 cursor-pointer"
                  value={cond.tag}
                  onChange={(e) => updateConditionTag(idx, e.target.value as ConditionTag)}
                  data-testid={`condition-tag-${idx}`}
                >
                  {CONDITION_TAGS.map((t) => (
                    <option key={t} value={t}>{t}</option>
                  ))}
                </select>

                {cond.tag !== 'Modality' && (
                  <input
                    className="flex-1 rounded-xl bg-white/[0.04] border border-white/[0.08] px-3 py-2 text-[13px] text-white placeholder:text-slate-500 focus:outline-none focus:ring-1 focus:ring-indigo-500/60"
                    placeholder="Match value…"
                    value={cond.value as string}
                    onChange={(e) => updateConditionStringValue(idx, e.target.value)}
                    data-testid={`condition-value-${idx}`}
                  />
                )}

                <button
                  type="button"
                  onClick={() => removeCondition(idx)}
                  className="flex-shrink-0 p-1.5 rounded-lg text-slate-500 hover:text-rose-400 hover:bg-rose-500/10 transition-colors"
                  aria-label="Remove condition"
                  data-testid={`remove-condition-${idx}`}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>

              {cond.tag === 'Modality' && (
                <div
                  className="flex flex-wrap gap-1.5 pl-1"
                  data-testid={`condition-modality-pills-${idx}`}
                >
                  {MODALITY_SUGGESTIONS.map((m) => {
                    const selected = (cond.value as string[]).includes(m);
                    return (
                      <button
                        key={m}
                        type="button"
                        onClick={() => toggleModalityValue(idx, m)}
                        data-testid={`modality-pill-${m}-${idx}`}
                        className={`rounded-lg px-2.5 py-1 text-[12px] font-semibold transition-all duration-150 ${
                          selected
                            ? 'bg-indigo-600 text-white ring-1 ring-indigo-400/60'
                            : 'bg-white/[0.04] text-slate-400 ring-1 ring-white/[0.08] hover:bg-white/[0.08] hover:text-slate-200'
                        }`}
                      >
                        {m}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      {/* Enabled toggle */}
      <div className="flex items-center gap-3">
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          onClick={() => setEnabled((v) => !v)}
          data-testid="rule-enabled-toggle"
          className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${enabled ? 'bg-indigo-600' : 'bg-white/[0.1]'}`}
        >
          <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${enabled ? 'translate-x-4' : 'translate-x-0.5'}`} />
        </button>
        <span className="text-[13px] text-slate-400">Rule enabled</span>
      </div>

      {/* PHI Assurance Gate */}
      <div className="space-y-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            role="switch"
            aria-checked={assuranceEnabled}
            onClick={() => setAssuranceEnabled((v) => !v)}
            data-testid="rule-assurance-toggle"
            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${assuranceEnabled ? 'bg-indigo-600' : 'bg-white/[0.1]'}`}
          >
            <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${assuranceEnabled ? 'translate-x-4' : 'translate-x-0.5'}`} />
          </button>
          <span className="text-[13px] text-slate-400">Enable PHI Assurance Gate</span>
        </div>
        {assuranceEnabled && (
          <div>
            <label className={labelCls}>Alert Webhook URL <span className="text-slate-500">(optional)</span></label>
            <input
              className={inputCls}
              placeholder="https://hooks.example.com/alert"
              value={assuranceWebhook}
              onChange={(e) => setAssuranceWebhook(e.target.value)}
              data-testid="rule-assurance-webhook"
            />
          </div>
        )}
      </div>

      {/* Result Return */}
      <div className="space-y-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            role="switch"
            aria-checked={resultReturnEnabled}
            onClick={() => setResultReturnEnabled((v) => !v)}
            data-testid="result-return-enabled-toggle"
            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${resultReturnEnabled ? 'bg-indigo-600' : 'bg-white/[0.1]'}`}
          >
            <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${resultReturnEnabled ? 'translate-x-4' : 'translate-x-0.5'}`} />
          </button>
          <span className="text-[13px] text-slate-400">Return results to PACS</span>
        </div>
        {resultReturnEnabled ? (
          <details open={showResultOverride} onToggle={(e) => setShowResultOverride((e.target as HTMLDetailsElement).open)}>
            <summary className="cursor-pointer text-[12px] text-slate-500 hover:text-slate-300 transition-colors select-none">
              Customise result destination
            </summary>
            <div className="mt-3 space-y-3 pl-1">
              <div>
                <label className={labelCls}>Protocol</label>
                <select
                  className={inputCls}
                  value={resultProtocol}
                  onChange={(e) => setResultProtocol(e.target.value as 'cstore' | 'dicomweb')}
                  data-testid="result-protocol"
                >
                  <option value="cstore">DICOM C-STORE</option>
                  <option value="dicomweb">DICOMweb (STOW-RS)</option>
                </select>
              </div>

              {resultProtocol === 'cstore' ? (
                <>
                  <div>
                    <label className={labelCls}>AE Title</label>
                    <input
                      className={inputCls}
                      placeholder="e.g. MYPACS"
                      value={resultAeTitle}
                      onChange={(e) => setResultAeTitle(e.target.value)}
                      data-testid="result-ae-title"
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Host</label>
                    <input
                      className={inputCls}
                      placeholder="e.g. pacs.example.com"
                      value={resultHost}
                      onChange={(e) => setResultHost(e.target.value)}
                      data-testid="result-host"
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Port</label>
                    <input
                      type="number"
                      min={1}
                      max={65535}
                      className={inputCls}
                      value={resultPort}
                      onChange={(e) => setResultPort(Number(e.target.value))}
                      data-testid="result-port"
                    />
                  </div>
                </>
              ) : (
                <div>
                  <label className={labelCls}>STOW-RS Base URL</label>
                  <input
                    className={inputCls}
                    placeholder="https://pacs.example.com/dicomweb"
                    value={resultEndpointUrl}
                    onChange={(e) => setResultEndpointUrl(e.target.value)}
                    data-testid="result-endpoint-url"
                  />
                </div>
              )}
            </div>
          </details>
        ) : (
          <p className="text-[12px] text-slate-500 italic px-1">
            Re-identified results will be stored for admin download.
          </p>
        )}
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
