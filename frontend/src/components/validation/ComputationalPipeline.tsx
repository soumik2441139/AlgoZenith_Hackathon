import { AlertTriangle, CheckCircle2, Clock, Loader2, XCircle } from 'lucide-react';

interface StageItem {
  stage: string;
  label: string;
  status: string;
  detail?: string | null;
}

interface ComputationalPipelineProps {
  stages: StageItem[];
}

/**
 * Connected computational execution pipeline with directional SVG signal paths.
 * Strictly reflects real backend stage statuses (never fabricates completion).
 */
export function ComputationalPipeline({ stages }: ComputationalPipelineProps) {
  if (!stages || stages.length === 0) return null;

  return (
    <div className="overflow-x-auto pb-1">
      <div className="flex min-w-[600px] items-stretch gap-0">
        {stages.map((st, idx) => {
          const isCompleted = st.status === 'completed';
          const isFailed = st.status === 'failed';
          const isPartial = st.status === 'partially_completed';
          const isRunning = st.status === 'running';

          const borderTone = isCompleted
            ? 'border-pass/40 bg-pass/5'
            : isFailed
            ? 'border-fail/45 bg-fail/10'
            : isPartial
            ? 'border-warn/45 bg-warn/10'
            : isRunning
            ? 'border-engine/60 bg-engine/10'
            : 'border-border bg-canvas/60';

          const strokeColor = isCompleted
            ? '#22C55E'
            : isFailed
            ? '#EF4444'
            : isPartial
            ? '#F59E0B'
            : isRunning
            ? '#52DDF5'
            : '#263746';

          return (
            <div key={st.stage} className="flex flex-1 items-center">
              <div
                className={`flex-1 rounded-lg border px-3 py-2.5 transition-colors ${borderTone}`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5 font-display text-xs font-semibold text-ink">
                    {isCompleted ? (
                      <CheckCircle2 className="h-3.5 w-3.5 text-pass" />
                    ) : isFailed ? (
                      <XCircle className="h-3.5 w-3.5 text-fail" />
                    ) : isRunning ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-engine" />
                    ) : isPartial ? (
                      <AlertTriangle className="h-3.5 w-3.5 text-warn" />
                    ) : (
                      <Clock className="h-3.5 w-3.5 text-ink-subtle" />
                    )}
                    <span className="capitalize">{st.stage}</span>
                  </div>
                  <span className="font-mono text-[9px] uppercase tracking-wider text-ink-subtle">
                    {st.status.replace(/_/g, ' ')}
                  </span>
                </div>
                <div
                  className="mt-1 truncate text-[10px] text-ink-muted"
                  title={st.detail || st.label}
                >
                  {st.detail || st.label}
                </div>
              </div>

              {idx < stages.length - 1 && (
                <svg
                  width="26"
                  height="16"
                  viewBox="0 0 26 16"
                  className="shrink-0"
                  aria-hidden="true"
                >
                  <line
                    x1="0"
                    y1="8"
                    x2="20"
                    y2="8"
                    stroke={strokeColor}
                    strokeWidth="1.75"
                    className={isCompleted || isRunning ? 'signal-dash' : ''}
                  />
                  <polygon points="19,4 25,8 19,12" fill={strokeColor} />
                </svg>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
