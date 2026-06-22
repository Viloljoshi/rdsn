'use client';

const STATUS_STYLES: Record<string, { bg: string; ring: string; text: string; dot: string; label: string }> = {
  // Standard pipeline
  received:          { bg: 'bg-slate-100',   ring: 'ring-slate-300',    text: 'text-slate-700',   dot: 'bg-slate-400',   label: 'Received' },
  anonymising:       { bg: 'bg-blue-50',     ring: 'ring-blue-600/20',    text: 'text-blue-700',    dot: 'bg-blue-500',    label: 'Anonymising' },
  anonymised:        { bg: 'bg-emerald-50',  ring: 'ring-emerald-600/20', text: 'text-emerald-700', dot: 'bg-emerald-500', label: 'Anonymised' },
  delivered:         { bg: 'bg-indigo-50',     ring: 'ring-indigo-600/20',    text: 'text-indigo-700',    dot: 'bg-indigo-500',    label: 'Delivered' },
  restoring:         { bg: 'bg-amber-50',    ring: 'ring-amber-600/20',   text: 'text-amber-700',   dot: 'bg-amber-500',   label: 'Restoring' },
  restored:          { bg: 'bg-violet-50',   ring: 'ring-violet-600/20',  text: 'text-violet-700',  dot: 'bg-violet-500',  label: 'Restored' },
  // AI routing branch
  pending_review:    { bg: 'bg-amber-50',    ring: 'ring-amber-600/20',   text: 'text-amber-700',   dot: 'bg-amber-500',   label: 'Pending Review' },
  blocked:           { bg: 'bg-rose-50',     ring: 'ring-rose-600/20',    text: 'text-rose-700',    dot: 'bg-rose-500',    label: 'Blocked' },
  forwarding:        { bg: 'bg-sky-50',      ring: 'ring-sky-600/20',     text: 'text-sky-700',     dot: 'bg-sky-500',     label: 'Sending to AI' },
  forwarded:         { bg: 'bg-blue-50',     ring: 'ring-blue-600/20',    text: 'text-blue-700',    dot: 'bg-blue-500',    label: 'Sent to AI' },
  results_received:  { bg: 'bg-purple-50',   ring: 'ring-purple-600/20',  text: 'text-purple-700',  dot: 'bg-purple-500',  label: 'AI Result Received' },
  reidentifying:     { bg: 'bg-violet-50',   ring: 'ring-violet-600/20',  text: 'text-violet-700',  dot: 'bg-violet-500',  label: 'Re-identifying' },
  ai_completed:      { bg: 'bg-emerald-50',  ring: 'ring-emerald-600/20', text: 'text-emerald-700', dot: 'bg-emerald-500', label: 'AI Completed' },
  forwarding_failed: { bg: 'bg-rose-50',     ring: 'ring-rose-600/20',    text: 'text-rose-700',    dot: 'bg-rose-500',    label: 'AI Send Failed' },
  // AI result delivery branch
  ai_result_received:  { bg: 'bg-purple-50', ring: 'ring-purple-600/20', text: 'text-purple-700', dot: 'bg-purple-500', label: 'AI Result Received' },
  ai_result_available: { bg: 'bg-indigo-50', ring: 'ring-indigo-600/20', text: 'text-indigo-700', dot: 'bg-indigo-500', label: 'AI Result Ready' },
  ai_result_delivered: { bg: 'bg-emerald-50', ring: 'ring-emerald-600/20', text: 'text-emerald-700', dot: 'bg-emerald-500', label: 'AI Result Delivered' },
  ai_result_failed:    { bg: 'bg-rose-50',   ring: 'ring-rose-600/20',   text: 'text-rose-700',   dot: 'bg-rose-500',   label: 'AI Result Failed' },
};

const FALLBACK = { bg: 'bg-slate-100', ring: 'ring-slate-300', text: 'text-slate-600', dot: 'bg-slate-400', label: '' };

/** Human-friendly label for a pipeline status (used by filters, badges, etc.). */
export function statusLabel(status: string): string {
  const known = STATUS_STYLES[status]?.label;
  if (known) return known;
  return status
    .split('_')
    .map((w) => (w === 'ai' ? 'AI' : w.charAt(0).toUpperCase() + w.slice(1)))
    .join(' ');
}

interface StatusBadgeProps {
  status: string;
  showSpinner?: boolean;
}

export function StatusBadge({ status, showSpinner = false }: StatusBadgeProps) {
  const style = STATUS_STYLES[status] ?? FALLBACK;
  const isInProgress = ['received', 'anonymising', 'restoring', 'forwarding', 'reidentifying'].includes(status);

  return (
    <span
      className={`inline-flex items-center gap-2 rounded-full px-3 py-1 text-xs font-semibold tracking-wide ring-1 ring-inset backdrop-blur-sm ${style.bg} ${style.ring} ${style.text}`}
      data-testid="status-badge"
      data-status={status}
    >
      {(showSpinner && isInProgress) ? (
        <span className="relative flex h-2 w-2">
          <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${style.dot}`} />
          <span className={`relative inline-flex h-2 w-2 rounded-full ${style.dot}`} />
        </span>
      ) : (
        <span className={`inline-flex h-1.5 w-1.5 rounded-full ${style.dot}`} />
      )}
      {style.label || status}
    </span>
  );
}
