'use client';

import { useState } from 'react';
import { Loader2 } from 'lucide-react';

export type TagAction = 'keep' | 'remove' | 'replace' | 'offset';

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

const ACTION_COLORS: Record<TagAction, string> = {
  keep:    'text-amber-700 bg-amber-50 border-amber-200',
  remove:  'text-slate-700 bg-slate-100 border-slate-200',
  replace: 'text-teal-700 bg-teal-50 border-teal-600/20',
  offset:  'text-emerald-700 bg-emerald-50 border-emerald-200',
};

const ACTION_LABELS: Record<TagAction, string> = {
  keep:    'Keep',
  remove:  'Remove',
  replace: 'Replace',
  offset:  'Offset',
};

const ACTIONS: TagAction[] = ['keep', 'remove', 'replace', 'offset'];

// Common DICOM PHI tags with friendly names
const COMMON_TAGS: { hex: string; name: string }[] = [
  { hex: '00100010', name: 'PatientName' },
  { hex: '00100020', name: 'PatientID' },
  { hex: '00100030', name: 'PatientBirthDate' },
  { hex: '00100040', name: 'PatientSex' },
  { hex: '00080020', name: 'StudyDate' },
  { hex: '00080030', name: 'StudyTime' },
  { hex: '00080090', name: 'ReferringPhysicianName' },
  { hex: '00080050', name: 'AccessionNumber' },
  { hex: '00081030', name: 'StudyDescription' },
  { hex: '00080080', name: 'InstitutionName' },
];

function groupByAction(tagActions: Record<string, TagAction>): Record<TagAction, string[]> {
  const grouped: Record<TagAction, string[]> = { keep: [], remove: [], replace: [], offset: [] };
  if (typeof tagActions !== 'object' || tagActions === null) return grouped;
  for (const [tag, action] of Object.entries(tagActions)) {
    if (action in grouped) {
      grouped[action].push(tag);
    }
  }
  return grouped;
}

export function ProfileEditor({ initial, onSubmit, onCancel, submitLabel = 'Save', readOnly }: ProfileEditorProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [description, setDescription] = useState(initial?.description ?? '');
  const [tagActions, setTagActions] = useState<Record<string, TagAction>>(
    (initial?.tag_actions as Record<string, TagAction>) ?? {},
  );
  const [newTagHex, setNewTagHex] = useState('');
  const [newTagAction, setNewTagAction] = useState<TagAction>('remove');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function setAction(hex: string, action: TagAction) {
    setTagActions((prev) => ({ ...prev, [hex]: action }));
  }

  function removeTag(hex: string) {
    setTagActions((prev) => {
      const next = { ...prev };
      delete next[hex];
      return next;
    });
  }

  function addCustomTag() {
    const hex = newTagHex.replace(/[\s()]/g, '').toLowerCase();
    if (!/^[0-9a-f]{8}$/.test(hex)) {
      setError('Tag must be an 8-character hex string (e.g. 00100010)');
      return;
    }
    setTagActions((prev) => ({ ...prev, [hex]: newTagAction }));
    setNewTagHex('');
    setError(null);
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

  const grouped = groupByAction(tagActions);
  const inputCls = 'w-full rounded-xl bg-white border border-slate-300 px-4 py-2.5 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-teal-500 focus:ring-2 focus:ring-teal-500/30';
  const labelCls = 'block text-[12px] font-medium text-slate-600 mb-1.5';

  return (
    <form onSubmit={handleSubmit} data-testid="profile-editor" className="space-y-5">
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-2.5 text-[13px] text-rose-700">
          {error}
        </div>
      )}

      {/* Name */}
      <div>
        <label className={labelCls}>Profile Name</label>
        <input
          className={inputCls}
          placeholder="e.g. Research — Keep Dates"
          value={name}
          onChange={(e) => setName(e.target.value)}
          data-testid="profile-name"
          readOnly={readOnly}
          required
        />
      </div>

      {/* Description */}
      <div>
        <label className={labelCls}>Description <span className="text-slate-500">(optional)</span></label>
        <input
          className={inputCls}
          placeholder="What this profile is used for"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          data-testid="profile-description"
          readOnly={readOnly}
        />
      </div>

      {/* Quick-set common tags */}
      {!readOnly && (
        <div>
          <label className={labelCls}>Common PHI Tags</label>
          <div className="space-y-1.5">
            {COMMON_TAGS.map(({ hex, name: tagName }) => (
              <div key={hex} className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3">
                <span className="w-40 text-[12px] font-mono text-slate-600">{tagName}</span>
                <div className="flex flex-wrap gap-1">
                  {ACTIONS.map((action) => (
                    <button
                      key={action}
                      type="button"
                      onClick={() => setAction(hex, action)}
                      className={`px-2.5 py-1 rounded-lg text-[11px] font-medium border transition-colors ${
                        tagActions[hex] === action
                          ? ACTION_COLORS[action]
                          : 'text-slate-500 bg-transparent border-slate-200 hover:border-slate-300'
                      }`}
                      data-testid={`tag-action-${hex}-${action}`}
                    >
                      {ACTION_LABELS[action]}
                    </button>
                  ))}
                </div>
                {tagActions[hex] && (
                  <button
                    type="button"
                    onClick={() => removeTag(hex)}
                    className="text-[11px] text-slate-500 hover:text-rose-600 transition-colors self-start sm:self-auto"
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Tag actions preview */}
      {Object.keys(tagActions).length > 0 && (
        <div>
          <label className={labelCls}>Tag Action Summary</label>
          <div className="rounded-xl bg-slate-50 border border-slate-200 divide-y divide-slate-100">
            {(ACTIONS).map((action) =>
              grouped[action].length > 0 ? (
                <div key={action} className="px-4 py-2.5 flex items-start gap-3">
                  <span className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-semibold ${ACTION_COLORS[action]}`}>
                    {ACTION_LABELS[action]}
                  </span>
                  <span className="text-[12px] text-slate-600 font-mono break-all">
                    {grouped[action].join(', ')}
                  </span>
                </div>
              ) : null,
            )}
          </div>
        </div>
      )}

      {/* Custom tag */}
      {!readOnly && (
        <div>
          <label className={labelCls}>Add Custom Tag Override</label>
          <div className="flex flex-col sm:flex-row sm:items-center gap-2">
            <input
              className="w-full sm:flex-1 rounded-xl bg-white border border-slate-300 px-4 py-2.5 text-[13px] font-mono text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-teal-500 focus:ring-2 focus:ring-teal-500/30"
              placeholder="00100010"
              value={newTagHex}
              onChange={(e) => setNewTagHex(e.target.value)}
              data-testid="custom-tag-hex"
              maxLength={8}
            />
            <select
              className="w-full sm:w-auto rounded-xl bg-white border border-slate-300 px-3 py-2.5 text-[13px] text-slate-900 focus:outline-none focus:border-teal-500 focus:ring-2 focus:ring-teal-500/30 cursor-pointer"
              value={newTagAction}
              onChange={(e) => setNewTagAction(e.target.value as TagAction)}
              data-testid="custom-tag-action"
            >
              {ACTIONS.map((a) => (
                <option key={a} value={a}>{ACTION_LABELS[a]}</option>
              ))}
            </select>
            <button
              type="button"
              onClick={addCustomTag}
              className="w-full sm:w-auto px-4 py-2.5 rounded-xl bg-slate-100 text-[13px] font-medium text-slate-700 hover:bg-slate-200 transition-colors"
              data-testid="add-custom-tag"
            >
              Add
            </button>
          </div>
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
            className="w-full sm:w-auto flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-gradient-to-r from-teal-600 to-cyan-600 text-[13px] font-semibold text-white shadow-md shadow-teal-500/20 hover:from-teal-500 hover:to-cyan-500 disabled:opacity-50 transition-all"
          >
            {submitting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {submitLabel}
          </button>
        </div>
      )}
    </form>
  );
}
