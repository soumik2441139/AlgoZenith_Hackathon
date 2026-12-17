import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Code2, RefreshCw, Terminal } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { EmptyState, SimulatedBadge, Surface, VerdictBadge } from '../components/Badges';
import { VerdictIntegrityBanner } from '../components/validation/VerdictIntegrityBanner';
import { ExecutionTimingBar } from '../components/validation/ExecutionTimingBar';
import { ComputationalPipeline } from '../components/validation/ComputationalPipeline';
import { CounterexampleReductionCard } from '../components/validation/CounterexampleReductionCard';
import { OutputDiffView } from '../components/validation/OutputDiffView';

/**
 * CodeDNA — Validation Investigation (Stitch Screen 04 / 03. VALIDATION).
 * Loads the session from `?session=<id>` or the most recent session from `/history`.
 */
export function ValidationInvestigationPage() {
  const [searchParams] = useSearchParams();
  const explicitId = searchParams.get('session');
  const [selectedTestId, setSelectedTestId] = useState<string | null>(null);

  const { data: recent = [], isLoading: loadingList } = useQuery({
    queryKey: ['validation-latest-list'],
    queryFn: () => api.getHistory(undefined, { limit: 10, offset: 0 }),
    enabled: !explicitId,
  });

  const targetSessionId = explicitId || recent[0]?.session_id || null;

  const {
    data: session,
    isLoading: loadingDetail,
    error,
    refetch,
  } = useQuery({
    queryKey: ['validation-investigation', targetSessionId],
    queryFn: () => api.getValidationSession(targetSessionId!),
    enabled: Boolean(targetSessionId),
  });

  if (loadingList || loadingDetail) {
    return (
      <div className="space-y-4">
        <div className="h-24 animate-pulse border-2 border-border-strong bg-surface" />
        <div className="h-64 animate-pulse border-2 border-border-strong bg-surface" />
      </div>
    );
  }

  if (error) {
    return (
      <EmptyState
        icon={<Terminal className="h-8 w-8 text-fail" />}
        title="COULD NOT LOAD VALIDATION RUN"
        description={formatErrorForDisplay(error)}
        action={
          <button
            type="button"
            onClick={() => refetch()}
            className="inline-flex items-center gap-1.5 border-2 border-border-strong bg-elevated px-3 py-1.5 text-xs uppercase"
          >
            <RefreshCw className="h-3.5 w-3.5" /> RETRY
          </button>
        }
      />
    );
  }

  if (!session) {
    return (
      <EmptyState
        icon={<Terminal className="h-8 w-8" />}
        title="NO VALIDATION RUN TO INVESTIGATE"
        description="Submit a C++17 solution in Programmer Workspace to inspect differential execution evidence, shrunk counterexamples, and AI explanations here."
        action={
          <Link
            to="/workspace"
            className="split-cap-btn inline-flex items-stretch border-2 border-light-outline text-xs font-bold uppercase dark:border-dark-outline"
          >
            <span className="flex w-8 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline">
              →
            </span>
            <span className="flex items-center gap-1.5 bg-light-primary px-4 py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
              <Code2 className="h-3.5 w-3.5" /> OPEN WORKSPACE
            </span>
          </Link>
        }
      />
    );
  }

  const results = session.results || [];
  const activeResult =
    results.find((r) => r.test_id === selectedTestId) ||
    results.find((r) => r.verdict === 'fail') ||
    results[0];

  const isFailure = session.verdict === 'verified_failure_found';
  const isPass = session.verdict === 'no_failure_found';
  const verdictHeadline = isFailure
    ? 'VERIFIED FAILURE FOUND'
    : isPass
      ? 'NO FAILURE FOUND'
      : (session.verdict || session.workflow_status || 'EVALUATED').replace(/_/g, ' ').toUpperCase();
  const ceResult = results.find((r) => r.verdict === 'fail') || null;
  const ceBytes = ceResult ? (ceResult.input_data || '').length : 0;

  return (
    <div className="space-y-6">
      {/* Stitch 04_validation.html — Monumental Brutalist Verdict Banner */}
      <section
        className={`flex flex-col items-start justify-between gap-4 border-2 border-light-outline p-5 sm:flex-row sm:items-center sm:p-6 dark:border-dark-outline ${
          isFailure
            ? 'bg-light-error-container text-light-on-error-container dark:bg-dark-error-container dark:text-dark-on-error-container'
            : isPass
              ? 'bg-light-success-container text-light-on-success-container dark:bg-dark-success-container dark:text-dark-on-success-container'
              : 'bg-light-warning-container text-light-on-warning-container dark:bg-dark-warning-container dark:text-dark-on-warning-container'
        }`}
      >
        <div className="space-y-1">
          <div className="font-mono text-xs uppercase tracking-widest">
            VERDICT // RUN {session.session_id} // {session.problem_title}
          </div>
          <h1 className="font-display text-3xl font-bold uppercase tracking-tight sm:text-4xl">
            {verdictHeadline}
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="border-2 border-light-outline bg-light-surface px-3 py-1.5 font-mono text-xs uppercase text-light-on-surface dark:border-dark-outline dark:bg-dark-surface dark:text-dark-on-surface">
            {results.length} TESTS // {ceBytes > 0 ? `${ceBytes} BYTES // ` : ''}
            {session.summary_metrics.duration_ms ?? '—'}ms
          </div>
          <Link
            to="/workspace"
            className="split-cap-btn inline-flex items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline"
          >
            <span className="flex w-8 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline">
              →
            </span>
            <span className="flex items-center bg-light-primary px-3 py-1.5 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
              RE-CHALLENGE
            </span>
          </Link>
        </div>
      </section>

      {/* Stitch 04_validation.html — 5-Stage Pipeline Strip */}
      <section className="grid grid-cols-2 border-2 border-light-outline bg-light-surface md:grid-cols-5 dark:border-dark-outline dark:bg-dark-surface">
        <div className="border-b-2 border-r-2 border-light-outline p-3 md:border-b-0 dark:border-dark-outline">
          <div className="font-mono text-xs font-semibold text-pass">01. PREPARE</div>
          <div className="font-mono text-xs text-ink-muted">C++17 Compiled</div>
        </div>
        <div className="border-b-2 border-light-outline p-3 md:border-b-0 md:border-r-2 dark:border-dark-outline">
          <div className="font-mono text-xs font-semibold text-pass">02. ANALYZE</div>
          <div className="font-mono text-xs text-ink-muted">
            {session.ai_analysis?.suspected_weaknesses?.length ?? 0} Hypotheses
          </div>
        </div>
        <div className="border-b-2 border-r-2 border-light-outline bg-light-primary p-3 text-light-on-primary md:border-b-0 dark:border-dark-outline dark:bg-dark-primary dark:text-dark-on-primary">
          <div className="flex items-center gap-1.5 font-mono text-xs font-bold">
            <span className="inline-block h-2 w-2 bg-signal-orange" />
            03. VALIDATE
          </div>
          <div className="font-mono text-xs opacity-90">
            {isFailure ? 'WA Confirmed' : isPass ? 'All Passed' : 'Evaluated'}
          </div>
        </div>
        <div className="border-r-2 border-light-outline p-3 dark:border-dark-outline">
          <div className="font-mono text-xs font-semibold text-pass">04. EXPLAIN</div>
          <div className="font-mono text-xs text-ink-muted">
            {ceResult ? 'Delta Shrunk' : 'Evidence Ready'}
          </div>
        </div>
        <div className="p-3">
          <div className="font-mono text-xs font-semibold text-pass">05. PERSIST</div>
          <div className="font-mono text-xs text-ink-muted">Graph Linked</div>
        </div>
      </section>

      {/* Header & Detailed Integrity Telemetry */}
      <Surface className="space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b-2 border-border-strong pb-3">
          <div className="text-[11px] font-semibold uppercase text-signal-orange">
            // EXECUTION_EVIDENCE // {session.session_id}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <VerdictBadge verdict={session.verdict} />
            <SimulatedBadge isSimulated={session.is_simulated} />
          </div>
        </div>

        <VerdictIntegrityBanner
          verdict={
            (session.summary_metrics.tests_budget_exhausted ?? 0) > 0
              ? 'budget_exhausted'
              : session.workflow_status === 'partially_completed' &&
                session.verdict !== 'verified_failure_found'
              ? 'partially_completed'
              : session.verdict === 'verified_failure_found'
              ? 'verified_failure'
              : session.verdict === 'no_failure_found'
              ? 'no_failure_found'
              : session.verdict === 'compilation_error'
              ? 'compilation_error'
              : session.verdict === 'infrastructure_failure'
              ? 'infrastructure_error'
              : 'inconclusive'
          }
          passedTests={session.summary_metrics.tests_passed ?? 0}
          verifiedFailedTests={session.summary_metrics.tests_failed ?? 0}
          referenceFailures={session.summary_metrics.tests_reference_failed ?? 0}
          infrastructureFailures={session.summary_metrics.tests_infrastructure_failed ?? 0}
          unexecutedTests={session.summary_metrics.tests_unexecuted ?? 0}
          budgetExhaustedTests={session.summary_metrics.tests_budget_exhausted ?? 0}
          counterexampleVerified={
            session.summary_metrics.counterexample_verified ??
            session.verdict === 'verified_failure_found'
          }
        />

        <ExecutionTimingBar
          passed={session.summary_metrics.tests_passed ?? 0}
          failed={session.summary_metrics.tests_failed ?? 0}
          inconclusive={session.summary_metrics.tests_inconclusive ?? 0}
          unexecuted={session.summary_metrics.tests_unexecuted ?? 0}
          durationMs={session.summary_metrics.duration_ms}
        />

        <ComputationalPipeline stages={session.stages} />
      </Surface>

      {/* Case Explorer + Diff & Counterexample Reduction */}
      {results.length > 0 && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <Surface className="p-4 lg:col-span-4">
            <div className="mb-3 border-b border-border pb-2 text-xs font-semibold uppercase">
              // TEST_CASES ({results.length})
            </div>
            <div className="max-h-80 space-y-1.5 overflow-y-auto">
              {results.map((r) => (
                <button
                  key={r.test_id}
                  type="button"
                  onClick={() => setSelectedTestId(r.test_id)}
                  className={`flex w-full items-center justify-between border-2 px-3 py-2 text-left text-xs ${
                    activeResult?.test_id === r.test_id
                      ? 'border-signal-orange bg-elevated font-semibold text-ink'
                      : 'border-border bg-canvas text-ink-muted hover:border-border-strong'
                  }`}
                >
                  <div>
                    <div>{r.test_id}</div>
                    <div className="text-[10px] text-ink-subtle">{r.strategy_id}</div>
                  </div>
                  <span
                    className={`uppercase ${
                      r.verdict === 'pass'
                        ? 'text-pass'
                        : r.verdict === 'fail'
                        ? 'text-fail'
                        : 'text-warn'
                    }`}
                  >
                    {r.verdict}
                  </span>
                </button>
              ))}
            </div>
          </Surface>

          <Surface className="space-y-4 p-4 lg:col-span-8">
            {activeResult && (
              <>
                <div className="flex items-center justify-between border-b border-border pb-2">
                  <span className="text-xs font-semibold uppercase">
                    // CASE_{activeResult.test_id} // {activeResult.strategy_id}
                  </span>
                  <span className="text-xs text-ink-muted">
                    {activeResult.runtime_ms ?? '—'} ms
                  </span>
                </div>
                {activeResult.counterexample && (
                  <CounterexampleReductionCard
                    originalInput={activeResult.input_data}
                    counterexample={activeResult.counterexample}
                  />
                )}
                <OutputDiffView
                  expected={activeResult.expected_output}
                  actual={activeResult.actual_output}
                />
              </>
            )}
          </Surface>
        </div>
      )}

      {/* Evidence-Grounded Explanation */}
      {session.explanation && (
        <Surface className="space-y-3 p-4 text-xs">
          <div className="border-b-2 border-border-strong pb-2 text-xs font-bold uppercase text-signal-orange">
            // EVIDENCE_GROUNDED_EXPLANATION
          </div>
          <p className="text-ink">{session.explanation.what_failed}</p>
          <p className="text-ink-muted">{session.explanation.investigation_guidance}</p>
        </Surface>
      )}
    </div>
  );
}
