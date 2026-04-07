'use client';

/** Threshold in seconds after which a non-terminal in-progress step is marked "Delayed". */
export const STUCK_THRESHOLD_SECONDS = 60;

const STEPS = [
  { key: 'received',    label: 'Received',    icon: '01' },
  { key: 'anonymising', label: 'Anonymising',  icon: '02' },
  { key: 'anonymised',  label: 'Anonymised',   icon: '03' },
  { key: 'delivered',   label: 'Delivered',    icon: '04' },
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
                        ? 'bg-gradient-to-r from-indigo-500 to-violet-500'
                        : 'bg-white/5'
                  }`}
                />

                {/* Step circle */}
                <div
                  className={`relative w-9 h-9 rounded-full flex items-center justify-center text-[11px] font-bold flex-shrink-0 transition-all duration-500
                    ${isComplete ? 'bg-gradient-to-br from-indigo-500 to-violet-600 text-white shadow-lg shadow-indigo-500/25' : ''}
                    ${isActive && !isStuck ? 'bg-slate-800 ring-2 ring-indigo-500 text-indigo-300 shadow-lg shadow-indigo-500/20' : ''}
                    ${isActive && isStuck ? 'bg-slate-800 ring-2 ring-amber-500 text-amber-300 shadow-lg shadow-amber-500/20' : ''}
                    ${isFuture ? 'bg-slate-800/50 text-slate-600 ring-1 ring-white/5' : ''}
                  `}
                  data-testid={`step-${step.key}`}
                >
                  {/* Pulse ring for active in-progress steps */}
                  {isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck && (
                    <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-indigo-500" />
                  )}

                  {isComplete ? (
                    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                    </svg>
                  ) : isActive && IN_PROGRESS_STATUSES.has(step.key) && !isStuck ? (
                    <span className="w-3 h-3 rounded-full border-2 border-indigo-400 border-t-transparent animate-spin" />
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
                        ? 'bg-gradient-to-r from-violet-500 to-indigo-500'
                        : 'bg-white/5'
                  }`}
                />
              </div>

              {/* Label */}
              <div className="mt-2.5 text-center">
                <span
                  className={`text-[11px] font-semibold tracking-wide transition-colors duration-300 ${
                    isActive
                      ? isStuck ? 'text-amber-400' : 'text-indigo-300'
                      : isComplete
                        ? 'text-slate-300'
                        : 'text-slate-600'
                  }`}
                >
                  {step.label}
                </span>
                {isActive && isStuck && (
                  <span
                    className="block text-[10px] text-amber-500/80 font-bold mt-0.5 uppercase tracking-wider"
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
