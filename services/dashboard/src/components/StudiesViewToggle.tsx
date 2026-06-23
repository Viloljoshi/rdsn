'use client';

import Link from 'next/link';
import { Workflow, ShieldCheck } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

/**
 * Source toggle for Study Management — Pipeline (anonymised studies) vs
 * Assurance Gate (re-verified studies). Implemented as links to two distinct
 * routes (/studies and /studies/assurance) so the selected view survives a
 * page refresh and is shareable by URL.
 */
export function StudiesViewToggle({ active }: { active: 'pipeline' | 'gate' }) {
  return (
    <div className="mb-6 lg:mb-7">
      <div className="inline-flex items-center gap-0.5 rounded-lg bg-slate-100 p-0.5 ring-1 ring-inset ring-slate-200">
        <Tab href="/studies" label="Anonymisation Pipeline" icon={Workflow} active={active === 'pipeline'} />
        <Tab href="/studies/assurance" label="Assurance Gate" icon={ShieldCheck} active={active === 'gate'} />
      </div>
    </div>
  );
}

function Tab({ href, label, icon: Icon, active }: {
  href: string; label: string; icon: LucideIcon; active: boolean;
}) {
  return (
    <Link
      href={href}
      className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[12px] font-semibold transition-all ${
        active
          ? 'bg-white text-violet-700 shadow-sm ring-1 ring-inset ring-slate-200'
          : 'text-slate-500 hover:text-slate-700'
      }`}
    >
      <Icon className="h-3.5 w-3.5" />
      {label}
    </Link>
  );
}
