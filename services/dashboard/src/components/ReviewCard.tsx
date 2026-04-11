'use client';

import { useState } from 'react';
import { Clock, CheckCircle2, XCircle, Loader2, MapPin, GitBranch } from 'lucide-react';

export interface ReviewStudy {
  alias_id: string;
  modality: string | null;
  study_description: string | null;
  rule_name: string | null;
  destination_name: string | null;
  updated_at: string | null;
}

interface ReviewCardProps {
  study: ReviewStudy;
  onApprove: (aliasId: string) => Promise<void>;
  onReject: (aliasId: string) => Promise<void>;
}

export function ReviewCard({ study, onApprove, onReject }: ReviewCardProps) {
  const [state, setState] = useState<'idle' | 'approving' | 'rejecting' | 'confirmed' | 'error'>('idle');
  const [confirm, setConfirm] = useState<'approve' | 'reject' | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleAction(action: 'approve' | 'reject') {
    setState(action === 'approve' ? 'approving' : 'rejecting');
    setErrorMsg(null);
    try {
      if (action === 'approve') {
        await onApprove(study.alias_id);
      } else {
        await onReject(study.alias_id);
      }
      setState('confirmed');
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : 'Action failed');
      setState('error');
    }
  }

  if (state === 'confirmed') return null;

  return (
    <div
      className="rounded-2xl bg-slate-900/50 border border-white/[0.06] p-5 flex flex-col gap-4 transition-colors hover:border-white/[0.1]"
      data-testid={`review-card-${study.alias_id}`}
    >
      {/* Study info */}
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 mb-1.5 flex-wrap">
            {study.modality && (
              <span className="flex-shrink-0 rounded-md bg-indigo-500/10 border border-indigo-500/20 px-2 py-0.5 text-[11px] font-bold text-indigo-400">
                {study.modality}
              </span>
            )}
            <span className="font-mono text-[12px] text-slate-400 truncate">{study.alias_id.slice(0, 12)}…</span>
          </div>
          {study.study_description ? (
            <p className="text-[13px] font-medium text-white line-clamp-2">{study.study_description}</p>
          ) : (
            <p className="text-[13px] italic text-slate-500">No study description</p>
          )}
        </div>
      </div>

      {/* Metadata */}
      <div className="flex flex-col gap-1.5">
        {study.rule_name && (
          <div className="flex items-center gap-2 text-[12px] text-slate-400">
            <GitBranch className="h-3.5 w-3.5 text-slate-500 flex-shrink-0" />
            <span>Matched rule: <span className="text-slate-300 font-medium">{study.rule_name}</span></span>
          </div>
        )}
        {study.destination_name && (
          <div className="flex items-center gap-2 text-[12px] text-slate-400">
            <MapPin className="h-3.5 w-3.5 text-slate-500 flex-shrink-0" />
            <span>Destination: <span className="text-slate-300 font-medium">{study.destination_name}</span></span>
          </div>
        )}
        {study.updated_at && (
          <div className="flex items-center gap-2 text-[12px] text-slate-500">
            <Clock className="h-3.5 w-3.5 flex-shrink-0" />
            <span>{new Date(study.updated_at).toLocaleString()}</span>
          </div>
        )}
      </div>

      {/* Error message */}
      {state === 'error' && errorMsg && (
        <div className="rounded-lg bg-rose-500/10 border border-rose-500/20 px-3 py-2 text-[12px] text-rose-400">
          {errorMsg}
        </div>
      )}

      {/* Actions */}
      <div className="flex items-center gap-2">
        {confirm === null ? (
          <>
            <button
              onClick={() => setConfirm('approve')}
              className="flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-[12px] font-semibold text-emerald-400 hover:bg-emerald-500/20 transition-colors"
              data-testid={`approve-btn-${study.alias_id}`}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              Approve
            </button>
            <button
              onClick={() => setConfirm('reject')}
              className="flex items-center gap-1.5 px-4 py-2 rounded-xl bg-rose-500/10 border border-rose-500/20 text-[12px] font-semibold text-rose-400 hover:bg-rose-500/20 transition-colors"
              data-testid={`reject-btn-${study.alias_id}`}
            >
              <XCircle className="h-3.5 w-3.5" />
              Reject
            </button>
          </>
        ) : (
          <div className="flex items-center gap-2">
            <span className="text-[12px] text-slate-400">
              {confirm === 'approve' ? 'Forward to AI vendor?' : 'Block this study?'}
            </span>
            <button
              onClick={() => handleAction(confirm)}
              disabled={state === 'approving' || state === 'rejecting'}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-semibold disabled:opacity-50 transition-colors ${
                confirm === 'approve'
                  ? 'bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30'
                  : 'bg-rose-500/20 text-rose-400 hover:bg-rose-500/30'
              }`}
              data-testid={`confirm-${confirm}-${study.alias_id}`}
            >
              {(state === 'approving' || state === 'rejecting') && <Loader2 className="h-3 w-3 animate-spin" />}
              Confirm
            </button>
            <button
              onClick={() => setConfirm(null)}
              disabled={state === 'approving' || state === 'rejecting'}
              className="px-3 py-1.5 rounded-lg text-[12px] text-slate-500 hover:text-slate-300 transition-colors disabled:opacity-50"
            >
              Cancel
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
