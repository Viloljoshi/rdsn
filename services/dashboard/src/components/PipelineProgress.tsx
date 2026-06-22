'use client';

/** Threshold in seconds after which a non-terminal in-progress step is marked "Delayed". */
export const STUCK_THRESHOLD_SECONDS = 60;

const STEPS = [
  { key: 'received',    label: 'Received',    icon: '01' },
  { key: 'anonymising', label: 'Anonymising',  icon: '02' },
  { key: 'anonymised',  label: 'Anonymised',   icon: '03' },
  { key: 'delivered',   label: 'Forwarded',    icon: '04' },
  { key: 'restoring',   label: 'Restoring',   icon: '05' },
  { key: 'restored',    label: 'Restored',    icon: '06' },
] as const;

type StepKey = (typeof STEPS)[number]['key'];

const STEP_ORDER: Record<StepKey, number> = {
  received: 0,
  anonymising: 1,
  anonymised: 2,
  delivered: 3,
  restoring: 4,
  restored: 5,
};

/** In-progress statuses that show a spinner and can go "Delayed". */
const IN_PROGRESS_STATUSES = new Set<StepKey>(['received', 'anonymising', 'restoring']);

/** AI routing branch statuses — shown in place of deliver/restore steps. */
export const AI_ROUTING_STATUSES = new Set([
  'pending_review', 'blocked', 'forwarding', 'forwarded',
  'results_received', 'reidentifying', 'ai_completed', 'forwarding_failed',
  'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
]);

// Single concise end-to-end row for the AI-routing journey. Received + Anonymised
// are always already done by the time a study is in this branch, so they lead in
// as completed context before the AI-specific stages.
const AI_STEPS = [
  { key: 'received',     label: 'Received',         icon: '01' },
  { key: 'anonymised',   label: 'Anonymised',       icon: '02' },
  { key: 'forwarded_ai', label: 'Forwarded to AI',  icon: '03' },
  { key: 'ai_results',   label: 'AI Results',       icon: '04' },
  { key: 'reidentified', label: 'Re-identified',    icon: '05' },
  { key: 'returned',     label: 'Returned to PACS', icon: '06' },
];

// Maps a backend status to the index of the step that is currently *active*.
// Earlier steps render complete; later steps render as future.
const AI_STEP_ORDER: Record<string, number> = {
  pending_review: 2,    // held before forwarding → "Forwarded to AI" pending
  forwarding: 2,        // forwarding to AI
  forwarded: 3,         // sent; awaiting AI results
  results_received: 4,  // results in; re-identifying next
  reidentifying: 4,     // re-identifying locally
  // Fully done — map past the last index so every step shows complete.
  ai_completed: 6,
  ai_result_received: 6,
  ai_result_available: 6,
  ai_result_delivered: 6,
  // Terminal failures — shown as an error on the relevant step.
  forwarding_failed: 2, // failed to forward → error on "Forwarded to AI"
  ai_result_failed: 5,  // failed on return → error on "Returned to PACS"
  blocked: 1,           // residual PHI → error on "Anonymised"
};

// Step keys that show a spinner while they are the active step (waiting stages).
const AI_IN_PROGRESS = new Set(['forwarded_ai', 'ai_results', 'reidentified']);
const AI_FAILED = new Set(['forwarding_failed', 'blocked', 'ai_result_failed']);

interface PipelineProgressProps {
  status: string;
  updatedAt?: string | null;
}

export function PipelineProgress({ status, updatedAt }: PipelineProgressProps) {
  const isAiRouting = AI_ROUTING_STATUSES.has(status);

  if (isAiRouting) {
    return <AiPipelineProgress status={status} updatedAt={updatedAt} />;
  }

  return <StandardPipelineProgress status={status} updatedAt={updatedAt} />;
}

function StandardPipelineProgress({ status, updatedAt }: PipelineProgressProps) {
  const currentIdx = STEP_ORDER[status as StepKey] ?? -1;

  const isStuck =
    IN_PROGRESS_STATUSES.has(status as StepKey) &&
    updatedAt != null &&
    (Date.now() - new Date(updatedAt).getTime()) / 1000 > STUCK_THRESHOLD_SECONDS;

  return (
    <div className="w-full" aria-label="Study pipeline progress">
      <div className="flex items-start">
        {STEPS.map((step, idx) => {
          const isComplete = idx < currentIdx;
          const isActive = idx === currentIdx;
          const isFuture = idx > currentIdx;

          return (
            <div key={step.key} className="flex-1 flex flex-col items-center">
              {/* Connector + circle */}
              <div className="w-full flex items-center">
                {/* Left connector */}
                <div
                  className={`flex-1 h-[2px] transition-all duration-500 ${
                    idx === 0
                      ? 'invisible'
                      : isComplete || isActive
                        ? 'bg-gradient-to-r from-violet-500 to-indigo-500'
                        : 'bg-slate-200'
                  }`}
                />

                {/* Step circle */}
                <div
                  className={`relative w-8 h-8 sm:w-9 sm:h-9 rounded-full flex items-center justify-center text-[10px] sm:text-[11px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-violet-500 to-indigo-600 text-white shadow-md shadow-violet-500/25' : ''}
                    ${isActive && !isStuck ? 'bg-white ring-2 ring-violet-500 text-violet-600 shadow-md shadow-violet-500/15' : ''}
                    ${isActive && isStuck ? 'bg-white ring-2 ring-amber-500 text-amber-600 shadow-md shadow-amber-500/15' : ''}
                    ${isFuture ? 'bg-slate-100 text-slate-400 ring-1 ring-slate-200' : ''}
                  `}
                  data-testid={`step-${step.key}`}
                >
                  {/* Pulse ring for active in-progress steps */}
                  {isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-violet-500" />
                  )}

                  {isComplete ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck ? (
                    <span className="w-3 h-3 rounded-full border-2 border-violet-500 border-t-transparent animate-spin" />
                  ) : (
                    <span className="tabular-nums">{step.icon}</span>
                  )}
                </div>

                {/* Right connector */}
                <div
                  className={`flex-1 h-[2px] transition-all duration-500 ${
                    idx === STEPS.length - 1
                      ? 'invisible'
                      : isComplete
                        ? 'bg-gradient-to-r from-indigo-500 to-violet-500'
                        : 'bg-slate-200'
                  }`}
                />
              </div>

              {/* Label */}
              <div className="mt-2.5 text-center">
                <span
                  className={`text-[10px] sm:text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                    isActive
                      ? isStuck ? 'text-amber-600' : 'text-violet-700'
                      : isComplete
                        ? 'text-slate-700'
                        : 'text-slate-400'
                  }`}
                >
                  {step.label}
                </span>
                {isActive && isStuck && (
                  <span
                    className="block text-[10px] text-amber-600 font-bold mt-0.5 uppercase tracking-wider"
                    data-testid="delayed-label"
                  >
                    Delayed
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

function AiPipelineProgress({ status }: PipelineProgressProps) {
  const isFailed = AI_FAILED.has(status);
  const currentIdx = AI_STEP_ORDER[status] ?? 0;

  return (
    <div className="w-full" aria-label="AI routing pipeline progress" data-testid="ai-pipeline-progress">
      <div className="flex items-start">
        {AI_STEPS.map((step, idx) => {
          const isComplete = !isFailed && idx < currentIdx;
          const isActive = idx === currentIdx;
          const isFuture = !isFailed && idx > currentIdx;
          const isError = isFailed && idx === currentIdx;

          return (
            <div key={step.key} className="flex-1 flex flex-col items-center">
              <div className="w-full flex items-center">
                <div className={`flex-1 h-[2px] transition-all duration-500 ${
                  idx === 0 ? 'invisible' : isComplete || (isActive && !isError) ? 'bg-gradient-to-r from-violet-500 to-indigo-500' : 'bg-slate-200'
                }`} />
                <div
                  className={`relative w-7 h-7 sm:w-8 sm:h-8 rounded-full flex items-center justify-center text-[10px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-violet-500 to-indigo-600 text-white shadow-md shadow-violet-500/25' : ''}
                    ${isActive && !isError ? 'bg-white ring-2 ring-violet-500 text-violet-600 shadow-md shadow-violet-500/15' : ''}
                    ${isError ? 'bg-white ring-2 ring-rose-500 text-rose-600 shadow-md shadow-rose-500/15' : ''}
                    ${isFuture ? 'bg-slate-100 text-slate-400 ring-1 ring-slate-200' : ''}
                  `}
                  data-testid={`step-ai-${step.key}`}
                >
                  {AI_IN_PROGRESS.has(step.key) && isActive && !isError && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-violet-500" />
                  )}
                  {isComplete ? (
                    <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isError ? (
                    <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                    </svg>
                  ) : isActive && AI_IN_PROGRESS.has(step.key) ? (
                    <span className="w-2.5 h-2.5 rounded-full border-2 border-violet-500 border-t-transparent animate-spin" />
                  ) : (
                    <span>{step.icon}</span>
                  )}
                </div>
                <div className={`flex-1 h-[2px] transition-all duration-500 ${
                  idx === AI_STEPS.length - 1 ? 'invisible' : isComplete ? 'bg-gradient-to-r from-indigo-500 to-violet-500' : 'bg-slate-200'
                }`} />
              </div>
              <div className="mt-2.5 text-center">
                <span className={`text-[10px] sm:text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                  isError ? 'text-rose-600' : isActive ? 'text-violet-700' : isComplete ? 'text-slate-700' : 'text-slate-400'
                }`}>
                  {step.label}
                </span>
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
