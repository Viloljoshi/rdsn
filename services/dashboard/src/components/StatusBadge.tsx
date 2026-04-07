'use client';

const STATUS_STYLES: Record<string, { bg: string; text: string; label: string }> = {
  received:    { bg: 'bg-gray-100',   text: 'text-gray-700',   label: 'Received' },
  anonymising: { bg: 'bg-blue-100',   text: 'text-blue-700',   label: 'Anonymising' },
  anonymised:  { bg: 'bg-green-100',  text: 'text-green-700',  label: 'Anonymised' },
  delivered:   { bg: 'bg-teal-100',   text: 'text-teal-700',   label: 'Delivered' },
  restoring:   { bg: 'bg-amber-100',  text: 'text-amber-700',  label: 'Restoring' },
  restored:    { bg: 'bg-purple-100', text: 'text-purple-700', label: 'Restored' },
};

const FALLBACK = { bg: 'bg-gray-100', text: 'text-gray-700', label: '' };

interface StatusBadgeProps {
  status: string;
  showSpinner?: boolean;
}

export function StatusBadge({ status, showSpinner = false }: StatusBadgeProps) {
  const style = STATUS_STYLES[status] ?? FALLBACK;
  const isInProgress = status === 'received' || status === 'anonymising' || status === 'restoring';

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${style.bg} ${style.text}${isInProgress ? ' animate-pulse' : ''}`}
      data-testid="status-badge"
      data-status={status}
    >
      {(showSpinner && isInProgress) && (
        <span className="w-2 h-2 rounded-full border border-current border-t-transparent animate-spin" />
      )}
      {style.label || status}
    </span>
  );
}
