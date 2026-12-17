/**
 * Linear/Sentry-inspired segmented horizontal outcome & timing breakdown bar.
 * Renders strictly from actual execution counts and measured duration_ms.
 */

interface ExecutionTimingBarProps {
  passed: number;
  failed: number;
  inconclusive: number;
  unexecuted?: number;
  durationMs?: number | null;
  label?: string;
}

export function ExecutionTimingBar({
  passed,
  failed,
  inconclusive,
  unexecuted = 0,
  durationMs,
  label = 'Execution Outcome Breakdown',
}: ExecutionTimingBarProps) {
  const total = Math.max(1, passed + failed + inconclusive + unexecuted);
  const pct = (n: number) => `${((n / total) * 100).toFixed(1)}%`;

  return (
    <div className="rounded-lg border border-border bg-canvas/80 p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-ink">{label}</span>
        <span className="tabular-nums font-mono text-[11px] text-ink-muted">
          {typeof durationMs === 'number' ? `${durationMs} ms wall time` : 'Wall time unavailable'}
        </span>
      </div>

      {/* Segmented horizontal bar */}
      <div className="mt-2.5 flex h-2 w-full overflow-hidden rounded-full bg-elevated">
        {passed > 0 && (
          <div
            style={{ width: pct(passed) }}
            className="h-full bg-pass transition-all duration-300"
            title={`Passed: ${passed}`}
          />
        )}
        {failed > 0 && (
          <div
            style={{ width: pct(failed) }}
            className="h-full bg-fail transition-all duration-300"
            title={`Verified Failed: ${failed}`}
          />
        )}
        {inconclusive > 0 && (
          <div
            style={{ width: pct(inconclusive) }}
            className="h-full bg-warn transition-all duration-300"
            title={`Inconclusive: ${inconclusive}`}
          />
        )}
        {unexecuted > 0 && (
          <div
            style={{ width: pct(unexecuted) }}
            className="h-full bg-border-strong transition-all duration-300"
            title={`Unexecuted: ${unexecuted}`}
          />
        )}
      </div>

      {/* Legend */}
      <div className="tabular-nums mt-2 flex flex-wrap items-center gap-4 font-mono text-[11px] text-ink-muted">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-pass" />
          Passed <strong className="text-ink">{passed}</strong>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-fail" />
          Verified Failed <strong className="text-ink">{failed}</strong>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-warn" />
          Inconclusive <strong className="text-ink">{inconclusive}</strong>
        </span>
        {unexecuted > 0 && (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-border-strong" />
            Unexecuted <strong className="text-ink">{unexecuted}</strong>
          </span>
        )}
      </div>
    </div>
  );
}
