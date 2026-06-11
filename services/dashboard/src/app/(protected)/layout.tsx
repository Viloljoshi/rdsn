'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import useSWR from 'swr';
import Link from 'next/link';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';
import { fetcher } from '@/lib/api-client';
import {
  LogOut, Shield, FileText, Settings, Activity,
  Cpu, MapPin, SlidersHorizontal, GitBranch, ClipboardList,
  ScrollText, ChevronRight, Server, User,
} from 'lucide-react';

const NAV_ITEMS = [
  {
    section: 'Operations',
    items: [
      { href: '/studies',  label: 'Study Management',  icon: FileText,   description: 'DICOM pipeline & studies' },
      { href: '/audit',    label: 'Audit Trail',       icon: ScrollText, description: 'Immutable event log' },
    ],
  },
  {
    section: 'Administration',
    items: [
      { href: '/settings', label: 'Configuration', icon: Settings, description: 'Build & download the edge CLI · system settings' },
    ],
  },
];

const AI_ROUTING_ITEMS = [
  { href: '/ai-routing/destinations',   label: 'Destinations',   icon: MapPin },
  { href: '/ai-routing/routing-rules',  label: 'Routing Rules',  icon: GitBranch },
  { href: '/ai-routing/profiles',       label: 'Profiles',       icon: SlidersHorizontal },
];

function ReviewQueueNavItem({ pathname }: { pathname: string }) {
  const { data } = useSWR<{ studies: unknown[] }>(
    '/review',
    fetcher,
    { refreshInterval: 10000, revalidateOnFocus: true },
  );
  const count = data?.studies?.length ?? 0;
  const isActive = pathname.startsWith('/review');

  return (
    <Link
      href="/review"
      className={`group mt-1 flex items-center gap-3 rounded-lg px-3 py-2.5 text-[13px] font-medium transition-all duration-200 ${
        isActive
          ? 'bg-white/[0.07] text-white shadow-sm'
          : 'text-slate-400 hover:bg-white/[0.04] hover:text-slate-200'
      }`}
    >
      <ClipboardList className={`h-[18px] w-[18px] transition-colors ${isActive ? 'text-indigo-400' : 'text-slate-500 group-hover:text-slate-400'}`} />
      Review Queue
      {count > 0 && (
        <span className="ml-auto flex h-5 min-w-5 items-center justify-center rounded-full bg-amber-500/20 px-1.5 text-[11px] font-semibold text-amber-400">
          {count > 99 ? '99+' : count}
        </span>
      )}
      {isActive && count === 0 && (
        <span className="ml-auto h-1.5 w-1.5 rounded-full bg-indigo-400" />
      )}
    </Link>
  );
}

const BREADCRUMB_MAP: Record<string, string> = {
  '/studies': 'Study Management',
  '/audit': 'Audit Trail',
  '/settings': 'Configuration',
};

function getBreadcrumbs(pathname: string) {
  const crumbs: { label: string; href?: string }[] = [{ label: 'Dashboard' }];
  if (pathname.startsWith('/studies/')) {
    crumbs.push({ label: 'Study Management', href: '/studies' });
    crumbs.push({ label: 'Study Detail' });
  } else if (BREADCRUMB_MAP[pathname]) {
    crumbs.push({ label: BREADCRUMB_MAP[pathname] });
  }
  return crumbs;
}

export default function ProtectedLayout({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isReady, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (isReady && !isAuthenticated) {
      router.replace('/login');
    }
  }, [isAuthenticated, isReady, router]);

  if (!isReady) return (
    <div className="min-h-screen flex items-center justify-center bg-[#060a13]">
      <div className="h-6 w-6 animate-spin rounded-full border-2 border-indigo-500 border-t-transparent" />
    </div>
  );
  if (!isAuthenticated) return null;

  function handleLogout() {
    logout();
    router.replace('/login');
  }

  const breadcrumbs = getBreadcrumbs(pathname);

  return (
    <div className="min-h-screen flex bg-[#060a13]">
      {/* ── Sidebar ── */}
      <aside className="w-[272px] flex-shrink-0 flex flex-col border-r border-white/[0.06] bg-[#0a0f1a]/80 backdrop-blur-xl">
        {/* Brand Header */}
        <div className="px-6 pt-6 pb-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 shadow-lg shadow-indigo-500/20">
              <Shield className="h-5 w-5 text-white" />
            </div>
            <div>
              <span className="text-[15px] font-bold tracking-tight text-white">RadiantShield</span>
              <span className="block text-[10px] font-semibold uppercase tracking-[0.15em] text-indigo-400/70">
                DICOM Security Platform
              </span>
            </div>
          </div>
        </div>

        {/* Version & Environment */}
        <div className="mx-5 mb-2 flex items-center gap-2">
          <span className="env-badge bg-emerald-500/15 text-emerald-400 ring-1 ring-inset ring-emerald-500/25">
            Production
          </span>
          <span className="text-[10px] text-slate-600 font-mono">v2.1.0</span>
        </div>

        {/* System Status */}
        <div className="mx-5 mb-5 flex items-center gap-2.5 rounded-lg bg-emerald-500/[0.06] px-3 py-2 ring-1 ring-inset ring-emerald-500/15">
          <div className="relative">
            <Server className="h-3.5 w-3.5 text-emerald-400" />
            <span className="absolute -top-0.5 -right-0.5 h-1.5 w-1.5 rounded-full bg-emerald-400" />
          </div>
          <div className="flex-1 min-w-0">
            <span className="text-[11px] font-semibold text-emerald-300/90 block leading-none">All Systems Operational</span>
            <span className="text-[9px] text-emerald-500/60 block mt-0.5">Gateway &middot; DICOM SCP &middot; Anon Engine</span>
          </div>
        </div>

        {/* User Card */}
        <div className="mx-5 mb-4 flex items-center gap-3 rounded-lg bg-white/[0.03] px-3 py-2.5 ring-1 ring-inset ring-white/[0.06]">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-500/15 ring-1 ring-inset ring-indigo-500/20">
            <User className="h-3.5 w-3.5 text-indigo-400" />
          </div>
          <div className="flex-1 min-w-0">
            <span className="text-[12px] font-medium text-slate-200 block truncate">System Administrator</span>
            <span className="text-[10px] text-slate-500 block">Full Access</span>
          </div>
        </div>

        {/* Divider */}
        <div className="mx-5 border-t border-white/[0.04] mb-3" />

        {/* Navigation — grouped by section */}
        <nav className="flex-1 px-3 space-y-4 overflow-y-auto">
          {NAV_ITEMS.map(({ section, items }) => (
            <div key={section}>
              <p className="px-3 mb-1.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-slate-600">
                {section}
              </p>
              <div className="space-y-0.5">
                {items.map(({ href, label, icon: Icon, description }) => {
                  const isActive = href === '/studies'
                    ? pathname.startsWith('/studies')
                    : pathname === href;

                  return (
                    <Link
                      key={href}
                      href={href}
                      className={`group flex items-center gap-3 rounded-lg px-3 py-2.5 transition-all duration-200 ${
                        isActive
                          ? 'bg-white/[0.07] shadow-sm'
                          : 'hover:bg-white/[0.04]'
                      }`}
                    >
                      <div className={`flex h-8 w-8 items-center justify-center rounded-lg transition-colors ${
                        isActive
                          ? 'bg-indigo-500/15 ring-1 ring-inset ring-indigo-500/25'
                          : 'bg-white/[0.03] ring-1 ring-inset ring-white/[0.06] group-hover:bg-white/[0.05]'
                      }`}>
                        <Icon className={`h-4 w-4 transition-colors ${
                          isActive ? 'text-indigo-400' : 'text-slate-500 group-hover:text-slate-400'
                        }`} />
                      </div>
                      <div className="flex-1 min-w-0">
                        <span className={`text-[13px] font-medium block leading-none ${
                          isActive ? 'text-white' : 'text-slate-400 group-hover:text-slate-200'
                        }`}>
                          {label}
                        </span>
                        <span className={`text-[10px] block mt-0.5 ${
                          isActive ? 'text-slate-400' : 'text-slate-600'
                        }`}>
                          {description}
                        </span>
                      </div>
                      {isActive && (
                        <span className="h-1.5 w-1.5 rounded-full bg-indigo-400 flex-shrink-0" />
                      )}
                    </Link>
                  );
                })}
              </div>
            </div>
          ))}

          {/* AI Routing section */}
          <div>
            <div className="flex items-center gap-2 px-3 mb-1.5">
              <Cpu className="h-3 w-3 text-indigo-400/60" />
              <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-indigo-400/60">
                AI Routing
              </p>
            </div>
            <div className="space-y-0.5">
              {AI_ROUTING_ITEMS.map(({ href, label, icon: Icon }) => {
                const isActive = pathname.startsWith(href);
                return (
                  <Link
                    key={href}
                    href={href}
                    className={`group flex items-center gap-3 rounded-lg px-3 py-2.5 transition-all duration-200 ${
                      isActive ? 'bg-white/[0.07] shadow-sm' : 'hover:bg-white/[0.04]'
                    }`}
                  >
                    <div className={`flex h-8 w-8 items-center justify-center rounded-lg transition-colors ${
                      isActive
                        ? 'bg-indigo-500/15 ring-1 ring-inset ring-indigo-500/25'
                        : 'bg-white/[0.03] ring-1 ring-inset ring-white/[0.06] group-hover:bg-white/[0.05]'
                    }`}>
                      <Icon className={`h-4 w-4 transition-colors ${
                        isActive ? 'text-indigo-400' : 'text-slate-500 group-hover:text-slate-400'
                      }`} />
                    </div>
                    <span className={`text-[13px] font-medium ${
                      isActive ? 'text-white' : 'text-slate-400 group-hover:text-slate-200'
                    }`}>
                      {label}
                    </span>
                    {isActive && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-indigo-400" />}
                  </Link>
                );
              })}
            </div>
          </div>

          {/* Review Queue */}
          <ReviewQueueNavItem pathname={pathname} />
        </nav>

        {/* Footer: Compliance + logout */}
        <div className="mt-auto border-t border-white/[0.06] px-4 py-4 space-y-3">
          <div>
            <p className="text-[9px] font-semibold uppercase tracking-[0.12em] text-slate-600 mb-2 px-1">
              Compliance Standards
            </p>
            <ComplianceBadgeStrip />
          </div>
          <button
            onClick={handleLogout}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[13px] font-medium text-slate-500 transition-colors hover:bg-rose-500/[0.06] hover:text-rose-400"
            title="Sign out of RadiantShield"
          >
            <LogOut className="h-4 w-4" />
            Sign Out
          </button>
        </div>
      </aside>

      {/* ── Main content ── */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Top bar */}
        <header className="flex items-center justify-between border-b border-white/[0.06] bg-[#0a0f1a]/60 backdrop-blur-lg px-8 py-3.5">
          {/* Breadcrumbs */}
          <nav className="flex items-center gap-1.5 text-[12px]" aria-label="Breadcrumb">
            {breadcrumbs.map((crumb, idx) => (
              <span key={idx} className="flex items-center gap-1.5">
                {idx > 0 && <ChevronRight className="h-3 w-3 text-slate-700" />}
                {crumb.href ? (
                  <Link href={crumb.href} className="text-slate-500 hover:text-slate-300 transition-colors">
                    {crumb.label}
                  </Link>
                ) : (
                  <span className={idx === breadcrumbs.length - 1 ? 'text-slate-200 font-medium' : 'text-slate-500'}>
                    {crumb.label}
                  </span>
                )}
              </span>
            ))}
          </nav>

          {/* Status indicators */}
          <div className="flex items-center gap-4">
            <div className="flex items-center gap-2 rounded-lg bg-white/[0.03] px-3 py-1.5 ring-1 ring-inset ring-white/[0.06]">
              <Activity className="h-3 w-3 text-emerald-400" />
              <span className="text-[11px] font-medium text-slate-400">Pipeline Active</span>
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
            </div>
          </div>
        </header>

        {/* Page content */}
        <main className="flex-1 overflow-y-auto px-8 py-8">{children}</main>

        {/* Footer */}
        <footer className="border-t border-white/[0.04] px-8 py-2.5 flex items-center justify-between">
          <span className="text-[10px] text-slate-700">
            RadiantShield DICOM Security Platform &middot; Protected Health Information (PHI) Compliant
          </span>
          <span className="text-[10px] text-slate-700 font-mono">
            Session Active
          </span>
        </footer>
      </div>
    </div>
  );
}
