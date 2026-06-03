'use client';

const STATUS_STYLES: Record<string, { bg: string; ring: string; text: string; dot: string; label: string }> = {
  // Standard pipeline
  received:          { bg: 'bg-slate-500/10',   ring: 'ring-slate-500/20',   text: 'text-slate-300',   dot: 'bg-slate-400',   label: 'Received' },
  anonymising:       { bg: 'bg-blue-500/10',    ring: 'ring-blue-500/25',    text: 'text-blue-300',    dot: 'bg-blue-400',    label: 'Anonymising' },
  anonymised:        { bg: 'bg-emerald-500/10', ring: 'ring-emerald-500/25', text: 'text-emerald-300', dot: 'bg-emerald-400', label: 'Anonymised' },
  delivered:         { bg: 'bg-cyan-500/10',    ring: 'ring-cyan-500/25',    text: 'text-cyan-300',    dot: 'bg-cyan-400',    label: 'Delivered' },
  restoring:         { bg: 'bg-amber-500/10',   ring: 'ring-amber-500/25',   text: 'text-amber-300',   dot: 'bg-amber-400',   label: 'Restoring' },
  restored:          { bg: 'bg-violet-500/10',  ring: 'ring-violet-500/25',  text: 'text-violet-300',  dot: 'bg-violet-400',  label: 'Restored' },
  // AI routing branch
  pending_review:    { bg: 'bg-amber-500/10',   ring: 'ring-amber-500/25',   text: 'text-amber-300',   dot: 'bg-amber-400',   label: 'Pending Review' },
  blocked:           { bg: 'bg-rose-500/10',    ring: 'ring-rose-500/25',    text: 'text-rose-300',    dot: 'bg-rose-500',    label: 'Blocked' },
  forwarding:        { bg: 'bg-sky-500/10',     ring: 'ring-sky-500/25',     text: 'text-sky-300',     dot: 'bg-sky-400',     label: 'Forwarding' },
  forwarded:         { bg: 'bg-blue-500/10',    ring: 'ring-blue-500/25',    text: 'text-blue-300',    dot: 'bg-blue-400',    label: 'Forwarded' },
  results_received:  { bg: 'bg-purple-500/10',  ring: 'ring-purple-500/25',  text: 'text-purple-300',  dot: 'bg-purple-400',  label: 'Results Received' },
  reidentifying:     { bg: 'bg-violet-500/10',  ring: 'ring-violet-500/25',  text: 'text-violet-300',  dot: 'bg-violet-400',  label: 'Re-identifying' },
  ai_completed:      { bg: 'bg-emerald-500/10', ring: 'ring-emerald-500/25', text: 'text-emerald-300', dot: 'bg-emerald-400', label: 'AI Completed' },
  forwarding_failed: { bg: 'bg-rose-500/10',    ring: 'ring-rose-500/25',    text: 'text-rose-300',    dot: 'bg-rose-500',    label: 'Forwarding Failed' },
};

const FALLBACK = { bg: 'bg-slate-500/10', ring: 'ring-slate-500/20', text: 'text-slate-400', dot: 'bg-slate-500', label: '' };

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
