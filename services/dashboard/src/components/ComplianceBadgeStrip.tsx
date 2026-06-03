'use client';

const BADGES = [
  { label: 'HIPAA',     color: 'text-emerald-400', ring: 'ring-emerald-500/20', bg: 'bg-emerald-500/[0.08]',
    tooltip: 'De-identification and PHI handling aligned with HIPAA Safe Harbor (45 CFR §164.514).' },
  { label: 'GDPR',      color: 'text-blue-400',    ring: 'ring-blue-500/20',    bg: 'bg-blue-500/[0.08]',
    tooltip: 'Personal data processing with lawful basis and pseudonymisation under GDPR Art. 25.' },
  { label: 'APA 1988',  color: 'text-cyan-400',    ring: 'ring-cyan-500/20',    bg: 'bg-cyan-500/[0.08]',
    tooltip: 'Compliant with the Australian Privacy Act 1988 and Australian Privacy Principles (APPs) for health records.' },
  { label: 'DPDP 2023', color: 'text-amber-400',   ring: 'ring-amber-500/20',   bg: 'bg-amber-500/[0.08]',
    tooltip: "Data protection obligations under India's Digital Personal Data Protection Act 2023." },
  { label: 'IT Act',    color: 'text-violet-400',   ring: 'ring-violet-500/20',  bg: 'bg-violet-500/[0.08]',
    tooltip: "Security and encryption practices compliant with India's Information Technology Act 2000." },
];

export function ComplianceBadgeStrip() {
  return (
    <div className="flex flex-wrap gap-1.5" aria-label="Compliance badges">
      {BADGES.map(({ label, color, ring, bg, tooltip }) => (
        <span
          key={label}
          title={tooltip}
          data-testid="compliance-badge"
          className={`inline-flex items-center rounded-md px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ring-1 ring-inset ${color} ${ring} ${bg}`}
        >
          {label}
        </span>
      ))}
    </div>
  );
}
