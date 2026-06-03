'use client';

import { MapPin, GitBranch, CheckCircle2, XCircle, Clock, Loader2 } from 'lucide-react';

export interface ForwardingInfo {
  status: string;
  rule_name?: string | null;
  destination_name?: string | null;
  updated_at?: string | null;
}

interface ForwardingStatusProps {
  info: ForwardingInfo;
}

const STATUS_DESCRIPTIONS: Record<string, string> = {
  pending_review:   'Waiting for admin approval before forwarding',
  blocked:          'Study rejected — will not be forwarded to AI vendor',
  forwarding:       'Transferring anonymised study to AI vendor',
  forwarded:        'Study received by AI vendor — awaiting AI results',
  results_received: 'AI results received — queued for re-identification',
  reidentifying:    'Re-injecting original patient data into AI results',
  ai_completed:     'AI results re-identified and ready for PACS delivery',
  forwarding_failed:'Failed to transfer study to AI vendor',
};

const AI_ROUTING_STATUSES = new Set([
  'pending_review', 'blocked', 'forwarding', 'forwarded',
  'results_received', 'reidentifying', 'ai_completed', 'forwarding_failed',
]);

function StatusIcon({ status }: { status: string }) {
  if (status === 'ai_completed') return <CheckCircle2 className="h-4 w-4 text-emerald-400" data-testid="forwarding-icon-success" />;
  if (status === 'forwarding_failed' || status === 'blocked') return <XCircle className="h-4 w-4 text-rose-400" data-testid="forwarding-icon-error" />;
  if (['forwarding', 'reidentifying', 'pending_review'].includes(status)) return (
    <Loader2 className="h-4 w-4 animate-spin text-indigo-400" data-testid="forwarding-icon-spinner" />
  );
  return <Clock className="h-4 w-4 text-slate-400" data-testid="forwarding-icon-waiting" />;
}

export function ForwardingStatus({ info }: ForwardingStatusProps) {
  if (!AI_ROUTING_STATUSES.has(info.status)) return null;

  const description = STATUS_DESCRIPTIONS[info.status];
  const isFailed = info.status === 'forwarding_failed' || info.status === 'blocked';
  const isCompleted = info.status === 'ai_completed';

  return (
    <div
      className={`rounded-2xl border p-5 backdrop-blur-sm ${
        isFailed
          ? 'bg-rose-500/[0.04] border-rose-500/20'
          : isCompleted
          ? 'bg-emerald-500/[0.04] border-emerald-500/20'
          : 'bg-slate-900/50 border-white/[0.06]'
      }`}
      data-testid="forwarding-status"
    >
      <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500 mb-4">AI Routing</h2>

      <div className="space-y-3">
        {/* Status line */}
        <div className="flex items-start gap-3">
          <StatusIcon status={info.status} />
          <div>
            <p className={`text-[13px] font-semibold ${isFailed ? 'text-rose-300' : isCompleted ? 'text-emerald-300' : 'text-white'}`}>
              {description}
            </p>
            {info.updated_at && (
              <p className="text-[12px] text-slate-500 mt-0.5">
                {new Date(info.updated_at).toLocaleString()}
              </p>
            )}
          </div>
        </div>

        {/* Rule and destination */}
        {(info.rule_name || info.destination_name) && (
          <div className="mt-3 border-t border-white/[0.05] pt-3 space-y-2">
            {info.rule_name && (
              <div className="flex items-center gap-2 text-[12px]">
                <GitBranch className="h-3.5 w-3.5 text-slate-500 flex-shrink-0" />
                <span className="text-slate-400">Matched rule:</span>
                <span className="text-slate-300 font-medium" data-testid="forwarding-rule-name">{info.rule_name}</span>
              </div>
            )}
            {info.destination_name && (
              <div className="flex items-center gap-2 text-[12px]">
                <MapPin className="h-3.5 w-3.5 text-slate-500 flex-shrink-0" />
                <span className="text-slate-400">Forwarded to:</span>
                <span className="text-slate-300 font-medium" data-testid="forwarding-destination-name">{info.destination_name}</span>
              </div>
            )}
          </div>
        )}

        {/* Progress checklist */}
        <div className="mt-3 border-t border-white/[0.05] pt-3 space-y-1.5">
          {[
            { key: ['pending_review', 'blocked', 'forwarding', 'forwarded', 'results_received', 'reidentifying', 'ai_completed', 'forwarding_failed'], label: 'AI routing triggered' },
            { key: ['forwarded', 'results_received', 'reidentifying', 'ai_completed'], label: 'Study forwarded to AI vendor' },
            { key: ['results_received', 'reidentifying', 'ai_completed'], label: 'AI results received' },
            { key: ['ai_completed'], label: 'Re-identification complete' },
          ].map(({ key, label }) => {
            const done = key.includes(info.status);
            return (
              <div key={label} className="flex items-center gap-2 text-[12px]">
                {done
                  ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 flex-shrink-0" />
                  : <div className="h-3.5 w-3.5 rounded-full border border-white/[0.1] flex-shrink-0" />
                }
                <span className={done ? 'text-slate-300' : 'text-slate-600'}>{label}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
