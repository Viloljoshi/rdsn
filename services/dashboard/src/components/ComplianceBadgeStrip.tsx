'use client';

const BADGES = [
  { label: 'HIPAA',     color: 'text-emerald-400', ring: 'ring-emerald-500/20', bg: 'bg-emerald-500/[0.08]' },
  { label: 'GDPR',      color: 'text-blue-400',    ring: 'ring-blue-500/20',    bg: 'bg-blue-500/[0.08]' },
  { label: 'DPDP 2023', color: 'text-amber-400',   ring: 'ring-amber-500/20',   bg: 'bg-amber-500/[0.08]' },
  { label: 'IT Act',    color: 'text-violet-400',   ring: 'ring-violet-500/20',  bg: 'bg-violet-500/[0.08]' },
];

export function ComplianceBadgeStrip() {
  return (
    <div className="flex flex-wrap gap-1.5">
      {BADGES.map(({ label, color, ring, bg }) => (
        <span
          key={label}
          className={`inline-flex items-center rounded-md px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ring-1 ring-inset ${color} ${ring} ${bg}`}
        >
          {label}
        </span>
      ))}
    </div>
  );
}
