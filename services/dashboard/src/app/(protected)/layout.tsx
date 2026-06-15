'use client';

import { useEffect, useState } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import Link from 'next/link';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';
import { USER_MGMT_PERMISSIONS } from '@/lib/permissions';
import {
  LogOut, Shield, FileText, Settings, Activity,
  Cpu, MapPin, SlidersHorizontal, Users, ShieldCheck, Eye,
  ChevronRight, User, Menu, X,
  type LucideIcon,
} from 'lucide-react';

interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  description: string;
  adminOnly?: boolean;
}

const NAV_ITEMS: { section: string; items: NavItem[] }[] = [
  {
    section: 'Operations',
    items: [
      { href: '/studies',  label: 'Study Management',  icon: FileText,   description: 'Pipeline, studies & audit trail' },
    ],
  },
  {
    section: 'Administration',
    items: [
      { href: '/settings', label: 'Configuration',     icon: Settings,   description: 'System settings & delivery' },
    ],
  },
];

// Rendered last, after AI Routing (admin / user-management permission only).
const USER_MGMT_ITEM = { href: '/access', label: 'Access Control', icon: Users, description: 'Users & roles' };

const AI_ROUTING_ITEMS = [
  { href: '/ai-routing/destinations', label: 'Destinations', icon: MapPin,             description: 'AI vendor endpoints' },
  { href: '/ai-routing/profiles',     label: 'Profiles',     icon: SlidersHorizontal,  description: 'Anonymisation presets' },
];

function NavLink({
  href, label, description, icon: Icon, isActive, onNavigate,
}: {
  href: string;
  label: string;
  description?: string;
  icon: LucideIcon;
  isActive: boolean;
  onNavigate: () => void;
}) {
  return (
    <Link
      href={href}
      onClick={onNavigate}
      aria-current={isActive ? 'page' : undefined}
      className={`group flex items-center gap-3 rounded-xl px-3 py-2.5 transition-all duration-200 ${
        isActive
          ? 'bg-teal-50 ring-1 ring-inset ring-teal-600/20'
          : 'hover:bg-slate-100/70'
      }`}
    >
      <div className={`flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg transition-all duration-200 ${
        isActive
          ? 'bg-gradient-to-br from-teal-500 to-cyan-500 shadow-sm shadow-teal-500/30'
          : 'bg-slate-100 ring-1 ring-inset ring-slate-200 group-hover:bg-white group-hover:ring-slate-300'
      }`}>
        <Icon className={`h-[18px] w-[18px] transition-colors ${
          isActive ? 'text-white' : 'text-slate-400 group-hover:text-slate-600'
        }`} />
      </div>
      <div className="flex-1 min-w-0">
        <span className={`block text-[13px] font-semibold leading-tight ${
          isActive ? 'text-teal-900' : 'text-slate-700 group-hover:text-slate-900'
        }`}>
          {label}
        </span>
        {description && (
          <span className={`mt-0.5 block truncate text-[11px] leading-tight ${
            isActive ? 'text-teal-600/80' : 'text-slate-400'
          }`}>
            {description}
          </span>
        )}
      </div>
      {isActive && <span className="h-1.5 w-1.5 flex-shrink-0 rounded-full bg-teal-500" />}
    </Link>
  );
}

const BREADCRUMB_MAP: Record<string, string> = {
  '/studies': 'Study Management',
  '/settings': 'Configuration',
  '/access': 'Access Control',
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

function accessMeta(role: string | null, permissions: string[]) {
  if (role === 'admin') return { label: 'Full Access', bg: 'bg-teal-50', ring: 'ring-teal-600/20', text: 'text-teal-700', Icon: ShieldCheck };
  if ((permissions?.length ?? 0) > 0) return { label: 'Custom Access', bg: 'bg-blue-50', ring: 'ring-blue-600/20', text: 'text-blue-700', Icon: SlidersHorizontal };
  return { label: 'Read Only', bg: 'bg-slate-100', ring: 'ring-slate-300', text: 'text-slate-600', Icon: Eye };
}

function SidebarContent({ pathname, onNavigate, role, permissions }: { pathname: string; onNavigate: () => void; role: string | null; permissions: string[] }) {
  const canManageUsers = role === 'admin' || permissions.some((p) => USER_MGMT_PERMISSIONS.includes(p as never));
  return (
    <>
      {/* Brand Header */}
      <div className="px-5 pt-6 pb-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-teal-500 to-cyan-500 shadow-md shadow-teal-500/30">
            <Shield className="h-[22px] w-[22px] text-white" strokeWidth={2.25} />
          </div>
          <div className="min-w-0">
            <span className="block text-[16px] font-bold leading-tight tracking-tight text-slate-900">RadiantShield</span>
            <span className="block whitespace-nowrap text-[9px] font-semibold uppercase tracking-[0.13em] text-teal-600">
              DICOM Security Platform
            </span>
          </div>
        </div>
      </div>

      {/* Divider */}
      <div className="mx-5 border-t border-slate-200 mb-4 mt-1" />

      {/* Navigation — grouped by section */}
      <nav className="px-3 space-y-5">
        {NAV_ITEMS.map(({ section, items }) => {
          const visible = items.filter((it) => !it.adminOnly || canManageUsers);
          if (visible.length === 0) return null;
          return (
            <div key={section}>
              <p className="px-3 mb-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                {section}
              </p>
              <div className="space-y-1">
                {visible.map((item) => (
                  <NavLink
                    key={item.href}
                    href={item.href}
                    label={item.label}
                    description={item.description}
                    icon={item.icon}
                    isActive={item.href === '/studies' ? pathname.startsWith('/studies') : pathname === item.href}
                    onNavigate={onNavigate}
                  />
                ))}
              </div>
            </div>
          );
        })}

        {/* AI Routing section */}
        <div>
          <div className="flex items-center gap-1.5 px-3 mb-2">
            <Cpu className="h-3 w-3 text-teal-600" />
            <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-teal-600">
              AI Routing
            </p>
          </div>
          <div className="space-y-1">
            {AI_ROUTING_ITEMS.map((item) => (
              <NavLink
                key={item.href}
                {...item}
                isActive={pathname.startsWith(item.href)}
                onNavigate={onNavigate}
              />
            ))}
          </div>
        </div>

        {/* User Management — last; admin / user-management permission only */}
        {canManageUsers && (
          <div>
            <p className="px-3 mb-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">
              User Management
            </p>
            <div className="space-y-1">
              <NavLink
                href={USER_MGMT_ITEM.href}
                label={USER_MGMT_ITEM.label}
                description={USER_MGMT_ITEM.description}
                icon={USER_MGMT_ITEM.icon}
                isActive={pathname.startsWith(USER_MGMT_ITEM.href)}
                onNavigate={onNavigate}
              />
            </div>
          </div>
        )}
      </nav>
    </>
  );
}

export default function ProtectedLayout({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isReady, logout, role, permissions, username } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    if (isReady && !isAuthenticated) {
      router.replace('/login');
    }
  }, [isAuthenticated, isReady, router]);

  // Close the mobile drawer whenever the route changes.
  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  if (!isReady || !isAuthenticated) return null;

  function handleLogout() {
    logout();
    router.replace('/login');
  }

  const breadcrumbs = getBreadcrumbs(pathname);

  return (
    <div className="h-screen flex overflow-hidden bg-[var(--surface-base)]">
      {/* ── Mobile drawer overlay ── */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-slate-900/40 backdrop-blur-sm lg:hidden"
          onClick={() => setMobileOpen(false)}
          aria-hidden="true"
        />
      )}

      {/* ── Sidebar ── */}
      <aside
        className={`no-scrollbar fixed inset-y-0 left-0 z-40 w-[280px] max-w-[85vw] flex flex-col overflow-y-auto border-r border-slate-200 bg-white transition-transform duration-300 ease-in-out lg:static lg:z-auto lg:w-[272px] lg:flex-shrink-0 lg:translate-x-0 ${
          mobileOpen ? 'translate-x-0 shadow-2xl' : '-translate-x-full'
        }`}
      >
        {/* Mobile close button */}
        <button
          onClick={() => setMobileOpen(false)}
          className="absolute right-3 top-4 flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-700 lg:hidden"
          aria-label="Close navigation menu"
        >
          <X className="h-4 w-4" />
        </button>

        <SidebarContent pathname={pathname} onNavigate={() => setMobileOpen(false)} role={role} permissions={permissions} />

        {/* Footer: Compliance + account + logout */}
        <div className="mt-4 border-t border-slate-200 px-4 py-4 space-y-3">
          <div>
            <p className="text-[9px] font-semibold uppercase tracking-[0.12em] text-slate-400 mb-2 px-1">
              Compliance Standards
            </p>
            <ComplianceBadgeStrip />
          </div>

          {/* Signed-in account + role + sign out (one card) */}
          {(() => {
            const meta = accessMeta(role, permissions);
            const RoleIcon = meta.Icon;
            return (
              <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
                <div className="flex items-center gap-2.5 p-2.5">
                  <div className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-teal-500 to-cyan-500 shadow-sm shadow-teal-500/30">
                    <User className="h-[18px] w-[18px] text-white" />
                  </div>
                  <div className="flex-1 min-w-0">
                    <span className="text-[12px] font-semibold text-slate-800 block truncate" title={username ?? undefined}>
                      {username ?? 'Account'}
                    </span>
                    <span className={`mt-1 inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-semibold ring-1 ring-inset ${meta.bg} ${meta.ring} ${meta.text}`}>
                      <RoleIcon className="h-2.5 w-2.5" />
                      {meta.label}
                    </span>
                  </div>
                </div>
                <button
                  onClick={handleLogout}
                  className="flex w-full items-center gap-2 border-t border-slate-200 px-3 py-2 text-[12px] font-medium text-slate-500 transition-colors hover:bg-rose-50 hover:text-rose-600"
                  title="Sign out of RadiantShield"
                >
                  <LogOut className="h-3.5 w-3.5" />
                  Sign out
                </button>
              </div>
            );
          })()}
        </div>
      </aside>

      {/* ── Main content ── */}
      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        {/* Top bar */}
        <header className="sticky top-0 z-20 flex items-center justify-between gap-3 border-b border-slate-200 bg-white/85 backdrop-blur-lg px-4 sm:px-6 lg:px-8 py-3.5">
          <div className="flex items-center gap-3 min-w-0">
            {/* Hamburger (mobile/tablet only) */}
            <button
              onClick={() => setMobileOpen(true)}
              className="flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 ring-1 ring-inset ring-slate-200 hover:bg-slate-100 hover:text-slate-700 lg:hidden"
              aria-label="Open navigation menu"
            >
              <Menu className="h-5 w-5" />
            </button>

            {/* Breadcrumbs */}
            <nav className="flex items-center gap-1.5 text-[12px] min-w-0 overflow-hidden" aria-label="Breadcrumb">
              {breadcrumbs.map((crumb, idx) => (
                <span key={idx} className="flex items-center gap-1.5 min-w-0">
                  {idx > 0 && <ChevronRight className="h-3 w-3 text-slate-300 flex-shrink-0" />}
                  {crumb.href ? (
                    <Link href={crumb.href} className="text-slate-500 hover:text-slate-700 transition-colors whitespace-nowrap">
                      {crumb.label}
                    </Link>
                  ) : (
                    <span className={`truncate ${idx === breadcrumbs.length - 1 ? 'text-slate-900 font-medium' : 'text-slate-500'}`}>
                      {crumb.label}
                    </span>
                  )}
                </span>
              ))}
            </nav>
          </div>

          {/* Status indicators */}
          <div className="flex items-center gap-4 flex-shrink-0">
            <div className="flex items-center gap-2 rounded-lg bg-slate-50 px-3 py-1.5 ring-1 ring-inset ring-slate-200">
              <Activity className="h-3 w-3 text-emerald-500" />
              <span className="hidden sm:inline text-[11px] font-medium text-slate-500">Pipeline Active</span>
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
            </div>
          </div>
        </header>

        {/* Page content */}
        <main className="flex-1 min-h-0 overflow-y-auto px-4 sm:px-6 lg:px-8 py-6 lg:py-8">{children}</main>

        {/* Footer */}
        <footer className="border-t border-slate-200 px-4 sm:px-6 lg:px-8 py-2.5 flex flex-col sm:flex-row items-center sm:justify-between gap-1">
          <span className="text-[10px] text-slate-400 text-center sm:text-left">
            RadiantShield DICOM Security Platform &middot; Protected Health Information (PHI) Compliant
          </span>
          <span className="text-[10px] text-slate-400 font-mono">
            Session Active
          </span>
        </footer>
      </div>
    </div>
  );
}
