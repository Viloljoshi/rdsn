'use client';

const BADGES = [
  {
    label: 'HIPAA',
    subLabel: 'Health Data Privacy',
    tooltip: 'De-identification and PHI handling aligned with HIPAA Safe Harbor (45 CFR §164.514).',
  },
  {
    label: 'GDPR',
    subLabel: 'EU Data Protection',
    tooltip: 'Personal data processing with lawful basis and pseudonymisation under GDPR Art. 25.',
  },
  {
    label: 'DPDP 2023',
    subLabel: 'India Data Privacy',
    tooltip: "Data protection obligations under India's Digital Personal Data Protection Act 2023.",
  },
  {
    label: 'IT Act 2000',
    subLabel: 'India IT Compliance',
    tooltip: "Security and encryption practices compliant with India's Information Technology Act 2000.",
  },
];

export function ComplianceBadgeStrip() {
  return (
    <div className="flex items-center gap-2" aria-label="Compliance badges">
      {BADGES.map((badge) => (
        <div
          key={badge.label}
          title={badge.tooltip}
          className="flex flex-col items-center rounded border border-green-200 bg-green-50 px-2 py-0.5 cursor-default"
          data-testid="compliance-badge"
        >
          <span className="text-xs font-bold text-green-800 leading-tight">{badge.label}</span>
          <span className="text-[10px] text-green-600 leading-tight whitespace-nowrap" data-testid="compliance-sublabel">
            {badge.subLabel}
          </span>
        </div>
      ))}
    </div>
  );
}
