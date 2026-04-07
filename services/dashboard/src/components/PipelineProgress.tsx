'use client';

/** Threshold in seconds after which a non-terminal in-progress step is marked "Delayed". */
export const STUCK_THRESHOLD_SECONDS = 60;

const STEPS = [
  { key: 'received',    label: 'Received' },
  { key: 'anonymising', label: 'Anonymising' },
  { key: 'anonymised',  label: 'Anonymised' },
  { key: 'delivered',   label: 'Delivered' },
  { key: 'restoring',   label: 'Restoring' },
  { key: 'restored',    label: 'Restored' },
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

interface PipelineProgressProps {
  status: string;
  updatedAt?: string | null;
}

export function PipelineProgress({ status, updatedAt }: PipelineProgressProps) {
  const currentIdx = STEP_ORDER[status as StepKey] ?? -1;

  const isStuck =
    IN_PROGRESS_STATUSES.has(status as StepKey) &&
    updatedAt != null &&
    (Date.now() - new Date(updatedAt).getTime()) / 1000 > STUCK_THRESHOLD_SECONDS;

  return (
    <div className="w-full" aria-label="Study pipeline progress">
      <div className="flex items-start gap-0">
        {STEPS.map((step, idx) => {
          const isComplete = idx < currentIdx;
          const isActive = idx === currentIdx;
          const isFuture = idx > currentIdx;

          return (
            <div key={step.key} className="flex-1 flex flex-col items-center">
              {/* Connector line + circle row */}
              <div className="w-full flex items-center">
                {/* Left connector */}
                <div className={`flex-1 h-0.5 ${idx === 0 ? 'invisible' : isComplete || isActive ? 'bg-blue-500' : 'bg-gray-200'}`} />
                {/* Circle */}
                <div
                  className={`w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold border-2 flex-shrink-0
                    ${isComplete ? 'bg-blue-500 border-blue-500 text-white' : ''}
                    ${isActive && !isStuck ? 'bg-white border-blue-500 text-blue-600' : ''}
                    ${isActive && isStuck ? 'bg-white border-amber-400 text-amber-600' : ''}
                    ${isFuture ? 'bg-white border-gray-200 text-gray-300' : ''}
                  `}
                  data-testid={`step-${step.key}`}
                >
                  {isComplete ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck ? (
                    <span className="w-3 h-3 rounded-full border-2 border-blue-500 border-t-transparent animate-spin" />
                  ) : (
                    <span>{idx + 1}</span>
                  )}
                </div>
                {/* Right connector */}
                <div className={`flex-1 h-0.5 ${idx === STEPS.length - 1 ? 'invisible' : isComplete ? 'bg-blue-500' : 'bg-gray-200'}`} />
              </div>

              {/* Label */}
              <div className="mt-1.5 text-center">
                <span className={`text-xs font-medium ${isActive ? (isStuck ? 'text-amber-600' : 'text-blue-600') : isComplete ? 'text-gray-700' : 'text-gray-400'}`}>
                  {step.label}
                </span>
                {isActive && isStuck && (
                  <span
                    className="block text-[10px] text-amber-500 font-semibold mt-0.5"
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
