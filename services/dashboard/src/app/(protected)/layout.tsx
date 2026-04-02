'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import Link from 'next/link';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';
import { LogOut } from 'lucide-react';

export default function ProtectedLayout({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (!isAuthenticated) {
      router.replace('/login');
    }
  }, [isAuthenticated, router]);

  // Render nothing while redirecting — avoids flash of protected content
  if (!isAuthenticated) return null;

  function handleLogout() {
    logout();
    router.replace('/login');
  }

  return (
    <div className="min-h-screen flex flex-col">
      {/* Header */}
      <header className="bg-white border-b border-gray-200 px-6 py-3 flex items-center justify-between">
        <div className="flex items-center gap-6">
          <span className="text-lg font-bold text-gray-900">RadiantShield</span>
          <nav className="flex gap-4 text-sm">
            <Link
              href="/studies"
              className={`font-medium transition-colors ${pathname.startsWith('/studies') ? 'text-blue-600' : 'text-gray-600 hover:text-gray-900'}`}
            >
              Studies
            </Link>
            <Link
              href="/audit"
              className={`font-medium transition-colors ${pathname === '/audit' ? 'text-blue-600' : 'text-gray-600 hover:text-gray-900'}`}
            >
              Audit Log
            </Link>
            <Link
              href="/settings"
              className={`font-medium transition-colors ${pathname === '/settings' ? 'text-blue-600' : 'text-gray-600 hover:text-gray-900'}`}
            >
              Settings
            </Link>
          </nav>
        </div>
        <div className="flex items-center gap-4">
          <ComplianceBadgeStrip />
          <button
            onClick={handleLogout}
            className="flex items-center gap-1 text-sm text-gray-500 hover:text-gray-900 transition-colors"
            title="Sign out"
          >
            <LogOut className="w-4 h-4" />
            <span className="hidden sm:inline">Sign out</span>
          </button>
        </div>
      </header>

      {/* Page content */}
      <main className="flex-1 px-6 py-6">{children}</main>
    </div>
  );
}
