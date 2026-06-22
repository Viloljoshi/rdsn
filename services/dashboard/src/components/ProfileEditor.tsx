'use client';

import { useMemo, useState } from 'react';
import useSWR from 'swr';
import { Loader2, Search, X } from 'lucide-react';
import { fetcher } from '@/lib/api-client';

// Operator action vocabulary the engine understands. 'blank' = PS3.15 Z
// (present-but-empty); the rest map directly to anonymise() tag_actions.
export type TagAction = 'keep' | 'remove' | 'blank' | 'replace' | 'offset';

export interface ProfilePayload {
  name: string;
  description: string;
  tag_actions: Record<string, TagAction>;
}

interface ProfileEditorProps {
  initial?: Partial<ProfilePayload> & { is_preset?: boolean };
  onSubmit: (payload: ProfilePayload) => Promise<void>;
  onCancel: () => void;
  submitLabel?: string;
  readOnly?: boolean;
}

// One row from GET /cli/ps315-tags.
interface Ps315Tag {
  tag: string;       // 8-char hex, e.g. "00100010"
  keyword: string;   // "PatientName"
  action: string;    // PS3.15 baseline: remove | blank | dummy | remap_uid
  conditional: boolean;
}

const ACTIONS: TagAction[] = ['keep', 'remove', 'blank', 'replace', 'offset'];

const ACTION_COLORS: Record<TagAction, string> = {
  keep:    'text-amber-700 bg-amber-50 border-amber-200',
  remove:  'text-slate-700 bg-slate-100 border-slate-200',
  blank:   'text-rose-700 bg-rose-50 border-rose-200',
  replace: 'text-violet-700 bg-violet-50 border-violet-600/20',
  offset:  'text-emerald-700 bg-emerald-50 border-emerald-200',
};

const ACTION_LABELS: Record<TagAction, string> = {
  keep: 'Keep', remove: 'Remove', blank: 'Blank', replace: 'Replace', offset: 'Offset',
};

// ~18 high-value everyday PHI tags, always shown. hex → friendly name.
const COMMON_TAGS: { hex: string; name: string }[] = [
  { hex: '00100010', name: 'PatientName' },
  { hex: '00100020', name: 'PatientID' },
  { hex: '00100030', name: 'PatientBirthDate' },
  { hex: '00100040', name: 'PatientSex' },
  { hex: '00101010', name: 'PatientAge' },
  { hex: '00101020', name: 'PatientSize' },
  { hex: '00101030', name: 'PatientWeight' },
  { hex: '00080050', name: 'AccessionNumber' },
  { hex: '00080020', name: 'StudyDate' },
  { hex: '00080090', name: 'ReferringPhysicianName' },
  { hex: '00081070', name: 'OperatorsName' },
  { hex: '00081050', name: 'PerformingPhysicianName' },
  { hex: '00081030', name: 'StudyDescription' },
  { hex: '0008103E', name: 'SeriesDescription' },
  { hex: '00080080', name: 'InstitutionName' },
  { hex: '00080081', name: 'InstitutionAddress' },
  { hex: '00181000', name: 'DeviceSerialNumber' },
];

// PS3.15 baseline action → our operator action (for pre-filling staged tags).
function baselineToOperator(action: string): TagAction {
  switch (action) {
    case 'blank': return 'blank';
    case 'dummy': return 'replace';
    case 'remap_uid': return 'replace';
    default: return 'remove';
  }
}

const COMMON_HEX = new Set(COMMON_TAGS.map((t) => t.hex.toLowerCase()));

export function ProfileEditor({ initial, onSubmit, onCancel, submitLabel = 'Save', readOnly }: ProfileEditorProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [description, setDescription] = useState(initial?.description ?? '');
  const [tagActions, setTagActions] = useState<Record<string, TagAction>>(
    (initial?.tag_actions as Record<string, TagAction>) ?? {},
  );
  const [query, setQuery] = useState('');
  // Tags pulled in via search and staged below the bar (hex set). They render
  // with an editable rule even before they have an entry in tagActions.
  const [staged, setStaged] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The full PS3.15 table, fetched once from the engine (single source of truth).
  const { data: ps315 } = useSWR<{ version: string; tags: Ps315Tag[] }>(
    readOnly ? null : '/cli/ps315-tags', fetcher,
  );
  const tableByHex = useMemo(() => {
    const m = new Map<string, Ps315Tag>();
    for (const t of ps315?.tags ?? []) m.set(t.tag.toLowerCase(), t);
    return m;
  }, [ps315]);

  // Name-matching suggestions for the search bar (exclude common + already staged).
  const suggestions = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (q.length < 2 || !ps315) return [];
    const stagedSet = new Set(staged.map((h) => h.toLowerCase()));
    return ps315.tags
      .filter((t) => {
        const hex = t.tag.toLowerCase();
        if (COMMON_HEX.has(hex) || stagedSet.has(hex)) return false;
        return t.keyword.toLowerCase().includes(q) || hex.includes(q.replace(/[^0-9a-f]/g, ''));
      })
      .slice(0, 8);
  }, [query, ps315, staged]);

  function setAction(hex: string, action: TagAction) {
    setTagActions((prev) => ({ ...prev, [hex.toLowerCase()]: action }));
  }
  function clearAction(hex: string) {
    setTagActions((prev) => {
      const next = { ...prev };
      delete next[hex.toLowerCase()];
      return next;
    });
  }

  function stageTag(t: Ps315Tag) {
    const hex = t.tag.toLowerCase();
    setStaged((prev) => (prev.includes(hex) ? prev : [...prev, hex]));
    // Pre-fill with the PS3.15 baseline action so the row shows the default.
    setTagActions((prev) =>
      hex in prev ? prev : { ...prev, [hex]: baselineToOperator(t.action) },
    );
    setQuery('');
  }
  function unstageTag(hex: string) {
    setStaged((prev) => prev.filter((h) => h !== hex.toLowerCase()));
    clearAction(hex);
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (readOnly) return;
    setError(null);
    if (!name.trim()) { setError('Name is required'); return; }
    setSubmitting(true);
    try {
      await onSubmit({ name: name.trim(), description: description.trim(), tag_actions: tagActions });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save profile');
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls = 'w-full rounded-xl bg-white border border-slate-300 px-4 py-2.5 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet-500/30';
  const labelCls = 'block text-[12px] font-medium text-slate-600 mb-1.5';

  // Render a row of action buttons for one tag.
  const actionRow = (hex: string, friendly: string, baseline?: string) => {
    const current = tagActions[hex.toLowerCase()];
    return (
      <div key={hex} className="flex items-center gap-3">
        <span className="w-44 text-[12px] font-mono text-slate-300 truncate" title={`${friendly} (${hex})`}>
          {friendly}
          {baseline && (
            <span className="ml-1.5 text-[10px] text-slate-600">PS3.15: {baseline}</span>
          )}
        </span>
        <div className="flex gap-1">
          {ACTIONS.map((action) => (
            <button
              key={action}
              type="button"
              onClick={() => setAction(hex, action)}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-medium border transition-colors ${
                current === action
                  ? ACTION_COLORS[action]
                  : 'text-slate-500 bg-transparent border-white/[0.06] hover:border-white/[0.12]'
              }`}
              data-testid={`tag-action-${hex.toLowerCase()}-${action}`}
            >
              {ACTION_LABELS[action]}
            </button>
          ))}
        </div>
        {current && !COMMON_HEX.has(hex.toLowerCase()) && (
          <button
            type="button"
            onClick={() => unstageTag(hex)}
            className="text-[11px] text-slate-500 hover:text-rose-400 transition-colors"
            data-testid={`unstage-${hex.toLowerCase()}`}
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
    );
  };

  return (
    <form onSubmit={handleSubmit} data-testid="profile-editor" className="space-y-5">
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-2.5 text-[13px] text-rose-700">
          {error}
        </div>
      )}

      <div>
        <label className={labelCls}>Profile Name</label>
        <input className={inputCls} placeholder="e.g. Research — Keep Dates" value={name}
          onChange={(e) => setName(e.target.value)} data-testid="profile-name" readOnly={readOnly} required />
      </div>

      <div>
        <label className={labelCls}>Description <span className="text-slate-500">(optional)</span></label>
        <input className={inputCls} placeholder="What this profile is used for" value={description}
          onChange={(e) => setDescription(e.target.value)} data-testid="profile-description" readOnly={readOnly} />
      </div>

      <p className="text-[11px] text-slate-500 leading-relaxed">
        The full PS3.15 Basic Confidentiality Profile (~600 tags) is applied by default.
        Set a rule here only to <span className="text-slate-400">override</span> a specific tag.
      </p>

      {/* Common PHI tags — always shown */}
      {!readOnly && (
        <div>
          <label className={labelCls}>Common PHI Tags</label>
          <div className="space-y-1.5">
            {COMMON_TAGS.map(({ hex, name: tagName }) =>
              actionRow(hex, tagName, tableByHex.get(hex.toLowerCase())?.action),
            )}
          </div>
        </div>
      )}

      {/* Search the other ~600 tags */}
      {!readOnly && (
        <div>
          <label className={labelCls}>Search & Override Another Tag</label>
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <input
              className={`${inputCls} pl-9`}
              placeholder="Type a tag name, e.g. 'physician', 'date', 'uid'…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              data-testid="tag-search"
            />
            {suggestions.length > 0 && (
              <ul className="absolute z-10 mt-1 w-full rounded-xl bg-white border border-slate-200 shadow-xl overflow-hidden"
                  data-testid="tag-suggestions">
                {suggestions.map((t) => (
                  <li key={t.tag}>
                    <button
                      type="button"
                      onClick={() => stageTag(t)}
                      className="w-full text-left px-4 py-2 hover:bg-slate-50 flex items-center justify-between gap-3"
                      data-testid={`suggestion-${t.tag.toLowerCase()}`}
                    >
                      <span className="text-[13px] text-slate-800">{t.keyword || t.tag}</span>
                      <span className="text-[11px] font-mono text-slate-500">
                        {t.tag} · <span className="text-slate-400">default: {t.action}</span>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Staged tags — appear below the bar with an editable rule */}
          {staged.length > 0 && (
            <div className="mt-3 space-y-1.5 rounded-xl bg-slate-50 border border-slate-200 p-3">
              {staged.map((hex) => {
                const t = tableByHex.get(hex);
                return actionRow(hex, t?.keyword || hex, t?.action);
              })}
            </div>
          )}
        </div>
      )}

      {/* Actions */}
      {!readOnly && (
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
      )}
    </form>
  );
}
