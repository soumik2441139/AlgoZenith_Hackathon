import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Code2, History, RefreshCw, Search, X, XCircle } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { EmptyState, SimulatedBadge, Surface, VerdictBadge } from '../components/Badges';

const PAGE_SIZE = 20;

export function HistoryPage() {
  const [searchParams] = useSearchParams();
  const [modeFilter, setModeFilter] = useState<string>('');
  const [verdictFilter, setVerdictFilter] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [page, setPage] = useState<number>(0);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(
    () => searchParams.get('session')
  );

  useEffect(() => {
    const param = searchParams.get('session');
    if (param) {
      setSelectedSessionId(param);
    }
  }, [searchParams]);

  const { data: sessions = [], isLoading, error, refetch } = useQuery({
    queryKey: ['history', modeFilter, page],
    queryFn: () =>
      api.getHistory(modeFilter || undefined, {
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
  });

  const {
    data: selectedSession,
    isLoading: isLoadingDetail,
    error: detailError,
  } = useQuery({
    queryKey: ['session-detail', selectedSessionId],
    queryFn: () => api.getValidationSession(selectedSessionId!),
    enabled: Boolean(selectedSessionId),
  });

  const handleModeChange = (nextMode: string) => {
    setModeFilter(nextMode);
    setPage(0);
    setSelectedSessionId(null);
  };

  const filteredSessions = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return sessions.filter((s) => {
      if (verdictFilter && s.verdict !== verdictFilter) return false;
      if (!q) return true;
      return (
        s.session_id.toLowerCase().includes(q) ||
        s.problem_title.toLowerCase().includes(q) ||
        s.problem_id.toLowerCase().includes(q)
      );
    });
  }, [sessions, verdictFilter, searchQuery]);

  const firstFailure = selectedSession?.results?.find((r) => r.verdict === 'fail');

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">Validation History</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Persistent audit trail of your Programmer Mode and Problem Setter Mode sessions. Select any row to inspect counterexamples and explanations.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-ink-subtle" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search session or problem..."
              className="w-48 rounded-md border border-border-strong bg-elevated py-1.5 pl-8 pr-2.5 text-xs text-ink placeholder:text-ink-subtle"
            />
          </div>
          <select
            aria-label="Filter sessions by verdict"
            value={verdictFilter}
            onChange={(e) => setVerdictFilter(e.target.value)}
            className="rounded-md border border-border-strong bg-elevated px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="">All verdicts</option>
            <option value="verified_failure_found">Verified failure</option>
            <option value="no_failure_found">No failure found</option>
            <option value="inconclusive">Inconclusive</option>
            <option value="compilation_error">Compilation error</option>
          </select>
          <select
            aria-label="Filter sessions by mode"
            value={modeFilter}
            onChange={(e) => handleModeChange(e.target.value)}
            className="rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink"
          >
            <option value="">All modes</option>
            <option value="programmer">Programmer Mode</option>
            <option value="problem_setter">Problem Setter Mode</option>
          </select>
          <button
            type="button"
            onClick={() => refetch()}
            className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink hover:bg-border"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {isLoading ? (
        <div className="h-64 animate-pulse rounded-lg border border-border bg-surface" />
      ) : error ? (
        <EmptyState
          icon={<XCircle className="h-8 w-8 text-fail" />}
          title="Could not load validation history"
          description={formatErrorForDisplay(error)}
          action={
            <button
              type="button"
              onClick={() => refetch()}
              className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink hover:bg-border"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Retry
            </button>
          }
        />
      ) : sessions.length === 0 ? (
        <EmptyState
          icon={<History className="h-8 w-8 text-engine" />}
          title={page > 0 ? 'No more sessions on this page' : 'No validation sessions found'}
          description={
            page > 0
              ? 'Return to the previous page to view earlier validation sessions.'
              : 'Run a validation or mutation evaluation to build your persistent audit trail.'
          }
          action={
            page > 0 ? (
              <button
                type="button"
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink hover:bg-border"
              >
                <ChevronLeft className="h-3.5 w-3.5" /> Previous Page
              </button>
            ) : (
              <Link
                to="/workspace"
                className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-engine/50 bg-engine/15 px-3.5 py-1.5 text-xs font-medium text-engine hover:bg-engine/25"
              >
                <Code2 className="h-3.5 w-3.5" /> Start a Validation Session
              </Link>
            )
          }
        />
      ) : (
        <>
          <Surface className="p-3 sm:p-4">
            {/* Mobile Stitch History Cards (< md) */}
            <div className="space-y-3 md:hidden">
              {filteredSessions.map((s) => {
                const isSelected = selectedSessionId === s.session_id;
                return (
                  <button
                    key={s.session_id}
                    type="button"
                    onClick={() => setSelectedSessionId(isSelected ? null : s.session_id)}
                    className={`block w-full border-2 p-3 text-left transition-colors ${
                      isSelected
                        ? 'border-signal-orange bg-signal-orange/10'
                        : 'border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-xs font-bold text-engine">
                        {s.session_id}
                      </span>
                      <VerdictBadge verdict={s.verdict} />
                    </div>
                    <div className="mt-1 text-xs font-semibold text-ink">{s.problem_title}</div>
                    <div className="mt-2 flex items-center justify-between border-t border-border pt-2 font-mono text-[11px] text-ink-muted">
                      <span className="uppercase">
                        {s.mode.replace('_', ' ')} · {s.workflow_status}
                      </span>
                      <span className="tabular-nums">
                        {s.summary_metrics.tests_executed ?? '—'} tests
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Desktop Table (md+) */}
            <div className="hidden overflow-x-auto md:block">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border text-[11px] uppercase tracking-wider text-ink-subtle">
                <tr>
                  <th className="py-2 pr-4">Session ID</th>
                  <th className="py-2 pr-4">Problem</th>
                  <th className="py-2 pr-4">Mode</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 pr-4">Verdict</th>
                  <th className="py-2 pr-4">Tests</th>
                  <th className="py-2 pr-4">Inconclusive</th>
                  <th className="py-2">Data Source</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {filteredSessions.map((s) => {
                  const isSelected = selectedSessionId === s.session_id;
                  return (
                    <tr
                      key={s.session_id}
                      onClick={() => setSelectedSessionId(isSelected ? null : s.session_id)}
                      className={`cursor-pointer transition-colors ${
                        isSelected ? 'bg-engine/10' : 'hover:bg-elevated/50'
                      }`}
                    >
                      <td className="py-2.5 pr-4 font-mono text-[11px] text-engine">{s.session_id}</td>
                      <td className="py-2.5 pr-4 text-ink">{s.problem_title}</td>
                      <td className="py-2.5 pr-4 capitalize text-ink-muted">{s.mode.replace('_', ' ')}</td>
                      <td className="py-2.5 pr-4 font-mono text-[11px] text-ink-muted">{s.workflow_status}</td>
                      <td className="py-2.5 pr-4">
                        <VerdictBadge verdict={s.verdict} />
                      </td>
                      <td className="tabular-nums py-2.5 pr-4 font-mono text-ink-muted">
                        {s.summary_metrics.tests_executed ?? '—'}
                      </td>
                      <td className="tabular-nums py-2.5 pr-4 font-mono text-warn">
                        {s.summary_metrics.tests_inconclusive ?? 0}
                      </td>
                      <td className="py-2.5">
                        {s.is_simulated ? (
                          <SimulatedBadge isSimulated />
                        ) : (
                          <span className="font-mono text-[11px] text-pass">{s.data_source}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            </div>

            <div className="mt-4 flex items-center justify-between border-t border-border pt-3 text-xs text-ink-muted">
              <span>
                Page <strong className="text-ink">{page + 1}</strong> · Showing {sessions.length} session
                {sessions.length === 1 ? '' : 's'}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={page === 0}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-elevated px-2.5 py-1 text-xs text-ink disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" /> Prev
                </button>
                <button
                  type="button"
                  disabled={sessions.length < PAGE_SIZE}
                  onClick={() => setPage((p) => p + 1)}
                  className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-elevated px-2.5 py-1 text-xs text-ink disabled:opacity-40"
                >
                  Next <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </Surface>

          {selectedSessionId && (
            <Surface className="space-y-3 p-4">
              <div className="flex items-center justify-between gap-2 border-b border-border pb-2.5">
                <div>
                  <h3 className="text-sm font-semibold text-ink">
                    Session Details · <span className="font-mono text-engine">{selectedSessionId}</span>
                  </h3>
                  {selectedSession && (
                    <p className="mt-0.5 text-xs text-ink-muted">
                      {selectedSession.problem_title} · {selectedSession.mode.replace('_', ' ')} ·{' '}
                      {selectedSession.workflow_status}
                    </p>
                  )}
                </div>
                <button
                  type="button"
                  aria-label="Close session details"
                  onClick={() => setSelectedSessionId(null)}
                  className="rounded p-1 text-ink-muted hover:bg-elevated hover:text-ink"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              {isLoadingDetail ? (
                <div className="h-24 animate-pulse rounded border border-border bg-canvas" />
              ) : detailError ? (
                <div className="rounded border border-fail/40 bg-fail/10 p-3 text-xs text-fail">
                  {formatErrorForDisplay(detailError)}
                </div>
              ) : selectedSession ? (
                <div className="space-y-3 text-xs">
                  {selectedSession.error && (
                    <div className="rounded border border-fail/40 bg-fail/10 p-2.5 text-fail">
                      <strong>{selectedSession.error.code}:</strong> {selectedSession.error.message}
                    </div>
                  )}

                  {firstFailure && (
                    <div className="grid gap-3 md:grid-cols-3">
                      <div className="rounded border border-border bg-canvas p-2.5">
                        <div className="font-mono text-[10px] uppercase text-ink-subtle">Exposing Input</div>
                        <pre className="mt-1 overflow-x-auto font-mono text-[11px] text-ink">
                          {firstFailure.counterexample?.reduced_input || firstFailure.input_data}
                        </pre>
                      </div>
                      <div className="rounded border border-border bg-canvas p-2.5">
                        <div className="font-mono text-[10px] uppercase text-ink-subtle">Expected Output</div>
                        <pre className="mt-1 overflow-x-auto font-mono text-[11px] text-pass">
                          {firstFailure.expected_output ?? '—'}
                        </pre>
                      </div>
                      <div className="rounded border border-border bg-canvas p-2.5">
                        <div className="font-mono text-[10px] uppercase text-ink-subtle">Observed Output</div>
                        <pre className="mt-1 overflow-x-auto font-mono text-[11px] text-fail">
                          {firstFailure.actual_output ?? '—'}
                        </pre>
                      </div>
                    </div>
                  )}

                  {selectedSession.explanation && (
                    <div className="rounded border border-border bg-canvas p-3">
                      <div className="font-semibold text-ink">Evidence-Grounded Explanation</div>
                      <p className="mt-1 text-ink-muted">{selectedSession.explanation.what_failed}</p>
                      {selectedSession.explanation.investigation_guidance && (
                        <p className="mt-1.5 text-ink-subtle">{selectedSession.explanation.investigation_guidance}</p>
                      )}
                      {selectedSession.explanation.progressive_hints?.length > 0 && (
                        <ul className="mt-2 list-disc space-y-1 pl-4 text-ink-muted">
                          {selectedSession.explanation.progressive_hints.map((h) => (
                            <li key={h.level}>
                              <strong className="text-ink">{h.title}:</strong> {h.content}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}

                  {selectedSession.mutation_report && (
                    <div className="rounded border border-border bg-canvas p-3">
                      <div className="font-semibold text-ink">Mutation Evaluation Summary</div>
                      <p className="mt-1 text-ink-muted">
                        Detected {selectedSession.mutation_report.detected_mutants} /{' '}
                        {selectedSession.mutation_report.executable_mutants} executable mutants · Detection Rate:{' '}
                        <strong className="text-ink">
                          {selectedSession.mutation_report.mutation_detection_rate_available &&
                          selectedSession.mutation_report.mutation_detection_rate !== null
                            ? `${selectedSession.mutation_report.mutation_detection_rate}%`
                            : 'N/A'}
                        </strong>
                      </p>
                    </div>
                  )}
                </div>
              ) : null}
            </Surface>
          )}
        </>
      )}
    </div>
  );
}
