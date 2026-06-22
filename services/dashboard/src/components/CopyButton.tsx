'use client';

import { useState } from 'react';
import { Copy, Check } from 'lucide-react';

interface CopyButtonProps {
  /** Text written to the clipboard on click. */
  value: string;
  /** Tooltip + (optional) label shown in the idle state. */
  title?: string;
  /** Tooltip + (optional) label shown briefly after copying. */
  copiedTitle?: string;
  /** Container classes for the idle state. */
  className?: string;
  /** Container classes while showing the copied confirmation (falls back to `className`). */
  copiedClassName?: string;
  /** Icon size classes. */
  iconClassName?: string;
  /** When provided, renders a text label beside the icon (e.g. "Copy" / "Copied"). */
  label?: string;
}

/**
 * Copy-to-clipboard button with consistent feedback: the icon swaps to a green
 * check for ~1.8s after a successful copy. Used wherever the dashboard exposes a
 * copyable value (study IDs, hashes, commands, invite links).
 */
export function CopyButton({
  value,
  title = 'Copy',
  copiedTitle = 'Copied',
  className = 'text-slate-400 hover:text-slate-600 transition-colors flex-shrink-0',
  copiedClassName,
  iconClassName = 'h-3.5 w-3.5',
  label,
}: CopyButtonProps) {
  const [copied, setCopied] = useState(false);

  function handleCopy() {
    navigator.clipboard
      .writeText(value)
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1800);
      })
      .catch(() => {});
  }

  return (
    <button
      type="button"
      onClick={handleCopy}
      title={copied ? copiedTitle : title}
      className={`inline-flex items-center gap-1.5 ${copied && copiedClassName ? copiedClassName : className}`}
    >
      {copied ? (
        <Check className={`${iconClassName} text-emerald-600`} />
      ) : (
        <Copy className={iconClassName} />
      )}
      {label != null && <span>{copied ? copiedTitle : label}</span>}
    </button>
  );
}
