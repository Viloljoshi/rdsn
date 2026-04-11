'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import useSWR from 'swr';
import Link from 'next/link';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';
import { fetcher } from '@/lib/api-client';
import {
  LogOut, Shield, BarChart3, FileText, Settings, Activity,
  Cpu, MapPin, SlidersHorizontal, GitBranch, ClipboardList,
} from 'lucide-react';

const NAV_ITEMS = [
  { href: '/studies',  label: 'Studies',   icon: FileText },
  { href: '/audit',    label: 'Audit Log', icon: BarChart3 },
  { href: '/settings', label: 'Settings',  icon: Settings },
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

export default function ProtectedLayout({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (!isAuthenticated) {
      router.replace('/login');
    }
  }, [isAuthenticated, router]);

  if (!isAuthenticated) return null;

  function handleLogout() {
    logout();
    router.replace('/login');
  }

  return (
    <div className="min-h-screen flex bg-[#060a13]">
      {/* ── Sidebar ── */}
      <aside className="w-64 flex-shrink-0 flex flex-col border-r border-white/[0.06] bg-[#0a0f1a]/80 backdrop-blur-xl">
        {/* Brand */}
        <div className="px-6 py-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-600 shadow-lg shadow-indigo-500/20">
              <Shield className="h-5 w-5 text-white" />
            </div>
            <div>
              <span className="text-[15px] font-bold tracking-tight text-white">RadiantShield</span>
              <span className="block text-[10px] font-medium uppercase tracking-[0.15em] text-indigo-400/70">PHI Anonymisation</span>
            </div>
          </div>
        </div>

        {/* Status indicator */}
        <div className="mx-5 mb-5 flex items-center gap-2 rounded-lg bg-emerald-500/[0.08] px-3 py-2 ring-1 ring-inset ring-emerald-500/20">
          <Activity className="h-3.5 w-3.5 text-emerald-400" />
          <span className="text-[11px] font-semibold text-emerald-300/90">System Operational</span>
        </div>

        {/* Navigation */}
        <nav className="flex-1 px-3 space-y-0.5 overflow-y-auto">
          {NAV_ITEMS.map(({ href, label, icon: Icon }) => {
            const isActive = href === '/studies'
              ? pathname.startsWith('/studies')
              : pathname === href;

            return (
              <Link
                key={href}
                href={href}
                className={`group flex items-center gap-3 rounded-lg px-3 py-2.5 text-[13px] font-medium transition-all duration-200 ${
                  isActive
                    ? 'bg-white/[0.07] text-white shadow-sm'
                    : 'text-slate-400 hover:bg-white/[0.04] hover:text-slate-200'
                }`}
              >
                <Icon className={`h-[18px] w-[18px] transition-colors ${isActive ? 'text-indigo-400' : 'text-slate-500 group-hover:text-slate-400'}`} />
                {label}
                {isActive && (
                  <span className="ml-auto h-1.5 w-1.5 rounded-full bg-indigo-400" />
                )}
              </Link>
            );
          })}

          {/* AI Routing group */}
          <div className="pt-3 pb-1">
            <div className="flex items-center gap-2 px-3 py-1">
              <Cpu className="h-3.5 w-3.5 text-indigo-400/60" />
              <span className="text-[10px] font-semibold uppercase tracking-[0.15em] text-indigo-400/60">
                AI Routing
              </span>
            </div>
            {AI_ROUTING_ITEMS.map(({ href, label, icon: Icon }) => {
              const isActive = pathname.startsWith(href);
              return (
                <Link
                  key={href}
                  href={href}
                  className={`group flex items-center gap-3 rounded-lg px-3 py-2.5 text-[13px] font-medium transition-all duration-200 ${
                    isActive
                      ? 'bg-white/[0.07] text-white shadow-sm'
                      : 'text-slate-400 hover:bg-white/[0.04] hover:text-slate-200'
                  }`}
                >
                  <Icon className={`h-[18px] w-[18px] transition-colors ${isActive ? 'text-indigo-400' : 'text-slate-500 group-hover:text-slate-400'}`} />
                  {label}
                  {isActive && (
                    <span className="ml-auto h-1.5 w-1.5 rounded-full bg-indigo-400" />
                  )}
                </Link>
              );
            })}
          </div>

          {/* Review Queue */}
          <ReviewQueueNavItem pathname={pathname} />
        </nav>

        {/* Compliance + logout */}
        <div className="mt-auto border-t border-white/[0.06] px-4 py-4 space-y-3">
          <ComplianceBadgeStrip />
          <button
            onClick={handleLogout}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[13px] font-medium text-slate-500 transition-colors hover:bg-white/[0.04] hover:text-slate-300"
            title="Sign out"
          >
            <LogOut className="h-4 w-4" />
            Sign out
          </button>
        </div>
      </aside>

      {/* ── Main content ── */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Top bar */}
        <header className="flex items-center justify-between border-b border-white/[0.06] bg-[#0a0f1a]/60 backdrop-blur-lg px-8 py-4">
          <h2 className="text-sm font-semibold text-slate-300 capitalize">
            {pathname.startsWith('/studies/') ? 'Study Detail' : pathname.replace('/', '') || 'Studies'}
          </h2>
          <div className="flex items-center gap-3 text-[11px] text-slate-500">
            <span className="flex items-center gap-1.5">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
              Live
            </span>
          </div>
        </header>

        {/* Page content */}
        <main className="flex-1 overflow-y-auto px-8 py-8">{children}</main>
      </div>
    </div>
  );
}
