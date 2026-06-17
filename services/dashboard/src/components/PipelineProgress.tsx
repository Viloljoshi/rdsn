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

const AI_STEPS = [
  { key: 'pending_review',   label: 'Review',     icon: '04' },
  { key: 'forwarding',       label: 'Forwarding', icon: '05' },
  { key: 'forwarded',        label: 'Forwarded',  icon: '06' },
  { key: 'results_received', label: 'Results',    icon: '07' },
  { key: 'reidentifying',    label: 'Re-id',      icon: '08' },
  { key: 'ai_completed',     label: 'Complete',   icon: '09' },
];

const AI_STEP_ORDER: Record<string, number> = {
  pending_review: 0,
  forwarding: 1,
  forwarded: 2,
  results_received: 3,
  reidentifying: 4,
  ai_completed: 5,
  // Terminal failure — shows at step 1 (forwarding) as error
  forwarding_failed: 1,
  blocked: 0,
  // AI result statuses — full assurance pipeline is complete; all steps shown as complete
  ai_result_received: 6,
  ai_result_available: 6,
  ai_result_delivered: 6,
  ai_result_failed: 6,
};

const AI_IN_PROGRESS = new Set(['pending_review', 'forwarding', 'reidentifying']);
const AI_FAILED = new Set(['forwarding_failed', 'blocked']);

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
                        ? 'bg-gradient-to-r from-teal-500 to-cyan-500'
                        : 'bg-slate-200'
                  }`}
                />

                {/* Step circle */}
                <div
                  className={`relative w-8 h-8 sm:w-9 sm:h-9 rounded-full flex items-center justify-center text-[10px] sm:text-[11px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-teal-500 to-cyan-600 text-white shadow-md shadow-teal-500/25' : ''}
                    ${isActive && !isStuck ? 'bg-white ring-2 ring-teal-500 text-teal-600 shadow-md shadow-teal-500/15' : ''}
                    ${isActive && isStuck ? 'bg-white ring-2 ring-amber-500 text-amber-600 shadow-md shadow-amber-500/15' : ''}
                    ${isFuture ? 'bg-slate-100 text-slate-400 ring-1 ring-slate-200' : ''}
                  `}
                  data-testid={`step-${step.key}`}
                >
                  {/* Pulse ring for active in-progress steps */}
                  {isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-teal-500" />
                  )}

                  {isComplete ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck ? (
                    <span className="w-3 h-3 rounded-full border-2 border-teal-500 border-t-transparent animate-spin" />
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
                        ? 'bg-gradient-to-r from-cyan-500 to-teal-500'
                        : 'bg-slate-200'
                  }`}
                />
              </div>

              {/* Label */}
              <div className="mt-2.5 text-center">
                <span
                  className={`text-[10px] sm:text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                    isActive
                      ? isStuck ? 'text-amber-600' : 'text-teal-700'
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
      {/* First 3 steps are the standard prefix (received → assuring → assured) */}
      <div className="flex items-center mb-2">
        {['Received', 'Assuring', 'Assured'].map((label, idx) => (
          <div key={label} className="flex-1 flex flex-col items-center">
            <div className="w-full flex items-center">
              <div className={`flex-1 h-[2px] ${idx === 0 ? 'invisible' : 'bg-gradient-to-r from-teal-500 to-cyan-500'}`} />
              <div className="relative w-8 h-8 sm:w-9 sm:h-9 rounded-full flex items-center justify-center text-[11px] font-bold flex-shrink-0 bg-gradient-to-br from-teal-500 to-cyan-600 text-white shadow-md shadow-teal-500/25" data-testid={`step-ai-prefix-${idx}`}>
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                </svg>
              </div>
              <div className={`flex-1 h-[2px] bg-gradient-to-r from-cyan-500 to-teal-500`} />
            </div>
            <span className="mt-2.5 text-[10px] sm:text-[11px] font-semibold tracking-wide text-slate-700">{label}</span>
          </div>
        ))}
      </div>

      {/* AI branch label */}
      <div className="flex items-center gap-2 mb-2 px-1">
        <div className="flex-1 h-px bg-slate-200" />
        <span className="text-[10px] font-semibold uppercase tracking-[0.15em] text-teal-600/80 px-2">AI Routing</span>
        <div className="flex-1 h-px bg-slate-200" />
      </div>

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
                  idx === 0 ? 'invisible' : isComplete || (isActive && !isError) ? 'bg-gradient-to-r from-teal-500 to-cyan-500' : 'bg-slate-200'
                }`} />
                <div
                  className={`relative w-7 h-7 sm:w-8 sm:h-8 rounded-full flex items-center justify-center text-[10px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-teal-500 to-cyan-600 text-white shadow-md shadow-teal-500/25' : ''}
                    ${isActive && !isError ? 'bg-white ring-2 ring-teal-500 text-teal-600 shadow-md shadow-teal-500/15' : ''}
                    ${isError ? 'bg-white ring-2 ring-rose-500 text-rose-600 shadow-md shadow-rose-500/15' : ''}
                    ${isFuture ? 'bg-slate-100 text-slate-400 ring-1 ring-slate-200' : ''}
                  `}
                  data-testid={`step-ai-${step.key}`}
                >
                  {AI_IN_PROGRESS.has(step.key) && isActive && !isError && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-teal-500" />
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
                    <span className="w-2.5 h-2.5 rounded-full border-2 border-teal-500 border-t-transparent animate-spin" />
                  ) : (
                    <span>{step.icon}</span>
                  )}
                </div>
                <div className={`flex-1 h-[2px] transition-all duration-500 ${
                  idx === AI_STEPS.length - 1 ? 'invisible' : isComplete ? 'bg-gradient-to-r from-cyan-500 to-teal-500' : 'bg-slate-200'
                }`} />
              </div>
              <div className="mt-2.5 text-center">
                <span className={`text-[10px] sm:text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                  isError ? 'text-rose-600' : isActive ? 'text-teal-700' : isComplete ? 'text-slate-700' : 'text-slate-400'
                }`}>
                  {step.label}
                </span>
                {isError && (
                  <span className="block text-[10px] text-rose-600 font-bold mt-0.5 uppercase tracking-wider" data-testid="failed-label">
                    Failed
                  </span>
                )}
                {status === 'blocked' && idx === 0 && (
                  <span className="block text-[10px] text-rose-600 font-bold mt-0.5 uppercase tracking-wider" data-testid="blocked-label">
                    Blocked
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
