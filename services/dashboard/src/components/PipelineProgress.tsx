'use client';

/** Threshold in seconds after which a non-terminal in-progress step is marked "Delayed". */
export const STUCK_THRESHOLD_SECONDS = 60;

// Single, consistent end-to-end journey shown for EVERY study, regardless of how
// it was ingested. Received + Anonymised lead in as context; the remaining stages
// are the AI-routing path. There is no separate "restore" variant — re-identification
// is always shown as the same "Re-identified → Returned to PACS" tail.
const STEPS = [
  { key: 'received',     label: 'Received',         icon: '01' },
  { key: 'anonymised',   label: 'Anonymised',       icon: '02' },
  { key: 'forwarded_ai', label: 'Forwarded to AI',  icon: '03' },
  { key: 'ai_results',   label: 'AI Results',       icon: '04' },
  { key: 'reidentified', label: 'Re-identified',    icon: '05' },
  { key: 'returned',     label: 'Returned to PACS', icon: '06' },
] as const;

// Maps every backend status to the index of the step that is currently *active*.
// Earlier steps render complete; later steps render as future. An index past the
// last step (6) means the whole journey is complete.
const STEP_ORDER: Record<string, number> = {
  // Intake
  receiving: 0,
  received: 0,
  // Anonymisation
  anonymising: 1,
  anonymised: 2,        // anonymised → forwarding to AI is the next stage
  blocked: 1,           // residual PHI → error on "Anonymised"
  // Forward to AI
  pending_review: 2,
  forwarding: 2,
  forwarding_failed: 2, // error on "Forwarded to AI"
  forwarded: 3,         // sent; awaiting AI results
  delivered: 3,         // legacy "delivered" ≈ forwarded out
  // Results + re-identification
  results_received: 4,
  reidentifying: 4,
  restoring: 4,         // legacy re-identification ≈ re-identifying
  ai_result_failed: 5,  // error on "Returned to PACS"
  // Complete
  ai_completed: 6,
  ai_result_received: 6,
  ai_result_available: 6,
  ai_result_delivered: 6,
  restored: 6,
};

/** Statuses whose active step shows a spinner — and can go "Delayed" when stale. */
const WAITING_STATUSES = new Set([
  'receiving', 'received', 'anonymising', 'pending_review',
  'forwarding', 'forwarded', 'results_received', 'reidentifying', 'restoring',
]);

/** Terminal-failure statuses — shown as an error on the active step. */
const FAILED_STATUSES = new Set(['forwarding_failed', 'blocked', 'ai_result_failed']);

// Kept for other components (e.g. the study-detail header copy). Unchanged set.
export const AI_ROUTING_STATUSES = new Set([
  'pending_review', 'blocked', 'forwarding', 'forwarded',
  'results_received', 'reidentifying', 'ai_completed', 'forwarding_failed',
  'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
]);

interface PipelineProgressProps {
  status: string;
  updatedAt?: string | null;
  /** How the study was ingested — 'local' has no PACS to return results to. */
  inputSource?: string | null;
}

export function PipelineProgress({ status, updatedAt, inputSource }: PipelineProgressProps) {
  const isFailed = FAILED_STATUSES.has(status);
  const currentIdx = STEP_ORDER[status] ?? 0;
  // Local-mode studies never return to a PACS — the journey ends "Saved".
  const isLocal = inputSource === 'local';
  const isWaiting = WAITING_STATUSES.has(status);
  const isStuck =
    isWaiting &&
    updatedAt != null &&
    (Date.now() - new Date(updatedAt).getTime()) / 1000 > STUCK_THRESHOLD_SECONDS;

  return (
    <div className="w-full" aria-label="Study pipeline progress" data-testid="ai-pipeline-progress">
      <div className="flex items-start">
        {STEPS.map((step, idx) => {
          const isComplete = !isFailed && idx < currentIdx;
          const isActive = idx === currentIdx;
          const isFuture = !isFailed && idx > currentIdx;
          const isError = isFailed && idx === currentIdx;
          const showSpinner = isActive && isWaiting && !isStuck && !isError;

          return (
            <div key={step.key} className="flex-1 flex flex-col items-center">
              <div className="w-full flex items-center">
                {/* Left connector */}
                <div className={`flex-1 h-[2px] transition-all duration-500 ${
                  idx === 0
                    ? 'invisible'
                    : isComplete || (isActive && !isError)
                      ? 'bg-gradient-to-r from-violet-500 to-indigo-500'
                      : 'bg-slate-200'
                }`} />

                {/* Step circle */}
                <div
                  className={`relative w-8 h-8 sm:w-9 sm:h-9 rounded-full flex items-center justify-center text-[10px] sm:text-[11px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-violet-500 to-indigo-600 text-white shadow-md shadow-violet-500/25' : ''}
                    ${isActive && !isError && !isStuck ? 'bg-white ring-2 ring-violet-500 text-violet-600 shadow-md shadow-violet-500/15' : ''}
                    ${isActive && isStuck ? 'bg-white ring-2 ring-amber-500 text-amber-600 shadow-md shadow-amber-500/15' : ''}
                    ${isError ? 'bg-white ring-2 ring-rose-500 text-rose-600 shadow-md shadow-rose-500/15' : ''}
                    ${isFuture ? 'bg-slate-100 text-slate-400 ring-1 ring-slate-200' : ''}
                  `}
                  data-testid={`step-${step.key}`}
                >
                  {showSpinner && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-violet-500" />
                  )}

                  {isComplete ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isError ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                    </svg>
                  ) : showSpinner ? (
                    <span className="w-3 h-3 rounded-full border-2 border-violet-500 border-t-transparent animate-spin" />
                  ) : (
                    <span className="tabular-nums">{step.icon}</span>
                  )}
                </div>

                {/* Right connector */}
                <div className={`flex-1 h-[2px] transition-all duration-500 ${
                  idx === STEPS.length - 1
                    ? 'invisible'
                    : isComplete
                      ? 'bg-gradient-to-r from-indigo-500 to-violet-500'
                      : 'bg-slate-200'
                }`} />
              </div>

              {/* Label */}
              <div className="mt-2.5 text-center">
                <span className={`text-[10px] sm:text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                  isError
                    ? 'text-rose-600'
                    : isActive
                      ? isStuck ? 'text-amber-600' : 'text-violet-700'
                      : isComplete
                        ? 'text-slate-700'
                        : 'text-slate-400'
                }`}>
                  {step.key === 'returned' && isLocal ? 'Saved' : step.label}
                </span>
                {isActive && isStuck && (
                  <span
                    className="block text-[10px] text-amber-600 font-bold mt-0.5 uppercase tracking-wider"
                    data-testid="delayed-label"
                  >
                    Delayed
                  </span>
                )}
                {isError && (
                  <span
                    className="block text-[10px] text-rose-600 font-bold mt-0.5 uppercase tracking-wider"
                    data-testid={status === 'blocked' ? 'blocked-label' : 'failed-label'}
                  >
                    {status === 'blocked' ? 'Blocked' : 'Failed'}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
