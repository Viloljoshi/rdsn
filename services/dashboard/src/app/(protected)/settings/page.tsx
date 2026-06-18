'use client';

import { useAuth } from '@/contexts/auth-context';
import { EdgePackageForm } from '@/components/EdgePackageForm';
import { Lock } from 'lucide-react';

export default function SettingsPage() {
  const { can } = useAuth();
  const canEditConfig = can('config:edit');

  return (
    <div>
      {/* Page Header */}
      <div className="mb-8">
        <h1 className="page-title">Configuration</h1>
        <p className="page-subtitle max-w-lg">
          Build &amp; download the edge CLI. Changes take effect immediately and
          persist across service restarts.
        </p>
      </div>

      {!canEditConfig && (
        <div className="mb-6 flex items-center gap-2 rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-[13px] text-amber-800">
          <Lock className="h-4 w-4 flex-shrink-0 text-amber-600" />
          You have read-only access to configuration. Changes are disabled.
        </div>
      )}

      {/* ── Primary: Edge CLI Package (download with conditions) ── */}
      <EdgePackageForm />
    </div>
  );
}
