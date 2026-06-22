'use client';

import { Check } from 'lucide-react';

const BADGES = [
  { label: 'HIPAA',
    tooltip: 'De-identification and PHI handling aligned with HIPAA Safe Harbor (45 CFR §164.514).' },
  { label: 'GDPR',
    tooltip: 'Personal data processing with lawful basis and pseudonymisation under GDPR Art. 25.' },
  { label: 'APA 1988',
    tooltip: 'Compliant with the Australian Privacy Act 1988 and Australian Privacy Principles (APPs) for health records.' },
  { label: 'DPDP 2023',
    tooltip: "Data protection obligations under India's Digital Personal Data Protection Act 2023." },
  { label: 'IT Act',
    tooltip: "Security and encryption practices compliant with India's Information Technology Act 2000." },
];

export function ComplianceBadgeStrip() {
  return (
    <div className="grid grid-cols-2 gap-1.5" aria-label="Compliance badges">
      {BADGES.map(({ label, tooltip }) => (
        <span
          key={label}
          title={tooltip}
          data-testid="compliance-badge"
          className="inline-flex items-center gap-1.5 rounded-lg bg-white px-2 py-1.5 text-[10px] font-semibold text-slate-600 ring-1 ring-inset ring-slate-200 shadow-sm transition-colors hover:ring-violet-500/40 hover:text-slate-800"
        >
          <span className="flex h-3.5 w-3.5 flex-shrink-0 items-center justify-center rounded-full bg-emerald-100">
            <Check className="h-2.5 w-2.5 text-emerald-600" strokeWidth={3.5} />
          </span>
          {label}
        </span>
      ))}
    </div>
  );
}
