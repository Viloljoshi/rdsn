'use client';

import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { ReviewCard, type ReviewStudy } from '@/components/ReviewCard';
import { ClipboardList, Loader2 } from 'lucide-react';

interface ReviewResponse {
  studies: ReviewStudy[];
}

export default function ReviewQueuePage() {
  const { logout } = useAuth();
  const router = useRouter();

  const { data, error, isLoading, mutate } = useSWR<ReviewResponse>(
    '/review',
    fetcher,
    {
      refreshInterval: 5000,
      revalidateOnFocus: true,
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const studies = data?.studies ?? [];

  async function handleApprove(aliasId: string) {
    const res = await apiFetch(`/review/${aliasId}/approve`, { method: 'POST' });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
  }

  async function handleReject(aliasId: string) {
    const res = await apiFetch(`/review/${aliasId}/reject`, { method: 'POST' });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
  }

  return (
    <div>
      {/* Header */}
      <div className="mb-6">
        <h1 className="text-xl font-bold text-white">Review Queue</h1>
        <p className="text-[13px] text-slate-500 mt-0.5">
          Studies held for manual review before forwarding to AI vendors
        </p>
      </div>

      {/* Error */}
      {error && error?.status !== 401 && (
        <div className="mb-4 rounded-xl bg-amber-500/[0.08] border border-amber-500/20 px-4 py-3 text-[13px] text-amber-300">
          Unable to load review queue — please refresh.
        </div>
      )}

      {/* Loading */}
      {isLoading && !data && (
        <div className="flex items-center justify-center py-24 text-slate-500">
          <Loader2 className="h-5 w-5 animate-spin" />
        </div>
      )}

      {/* Empty state */}
      {!isLoading && studies.length === 0 && !error && (
        <div
          className="flex flex-col items-center justify-center py-24 gap-3"
          data-testid="review-empty-state"
        >
          <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
            <ClipboardList className="h-8 w-8 text-slate-600" />
          </div>
          <p className="text-[15px] font-semibold text-slate-400">No studies pending review</p>
          <p className="text-[13px] text-slate-600 text-center max-w-sm">
            Studies with high-risk modalities are held here for approval before being forwarded to AI vendors.
          </p>
        </div>
      )}

      {/* Study cards */}
      {studies.length > 0 && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {studies.map((study) => (
            <ReviewCard
              key={study.alias_id}
              study={study}
              onApprove={handleApprove}
              onReject={handleReject}
            />
          ))}
        </div>
      )}
    </div>
  );
}
