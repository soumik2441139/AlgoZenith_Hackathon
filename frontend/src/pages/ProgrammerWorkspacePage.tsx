import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Editor from '@monaco-editor/react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Copy,
  Lightbulb,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Upload,
  XCircle,
} from 'lucide-react';
import { api, ASYNC_JOBS_ENABLED, formatErrorForDisplay, pollAsyncJobUntilDone } from '../services/api';
import type { ProblemSpec, ValidationSession } from '../types/contracts';
import {
  formatCategory,
  HypothesisBadge,
  SimulatedBadge,
  Surface,
  VerdictBadge,
} from '../components/Badges';

export function ProgrammerWorkspacePage() {
  const queryClient = useQueryClient();
  const { data: problems = [], isLoading: loadingProblems } = useQuery({
    queryKey: ['problems'],
    queryFn: api.getProblems,
  });

  const [selectedProblemId, setSelectedProblemId] = useState<string>('');
  const activeProblemRef = useRef<string>('');
  const requestSeqRef = useRef<number>(0);
  useEffect(() => {
    activeProblemRef.current = selectedProblemId;
  }, [selectedProblemId]);
  const [sourceCode, setSourceCode] = useState<string>('');
  const [testCount, setTestCount] = useState<number>(30);
  const [seed, setSeed] = useState<number>(42);
  const [aiEnabled, setAiEnabled] = useState<boolean>(true);
  const [mistakePrio, setMistakePrio] = useState<boolean>(true);
  const [minimizationEnabled, setMinimizationEnabled] = useState<boolean>(true);
  const [validationProfile, setValidationProfile] = useState<'fast' | 'thorough'>('thorough');
  const [activeSession, setActiveSession] = useState<ValidationSession | null>(null);
  const [selectedTestId, setSelectedTestId] = useState<string | null>(null);
  const [revealedHintLevel, setRevealedHintLevel] = useState<number>(0);
  const [copiedText, setCopiedText] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [asyncStatus, setAsyncStatus] = useState<string | null>(null);

  const problem: ProblemSpec | undefined = problems.find((p) => p.problem_id === selectedProblemId);

  useEffect(() => {
    if (!selectedProblemId && problems.length > 0) {
      setSelectedProblemId(problems[0].problem_id);
      setSourceCode(problems[0].flawed_candidate || '');
    }
  }, [problems, selectedProblemId]);

  const handleSelectProblem = (id: string) => {
    requestSeqRef.current += 1;
    setSelectedProblemId(id);
    const next = problems.find((p) => p.problem_id === id);
    if (next) {
      setSourceCode(next.flawed_candidate || '');
      setActiveSession(null);
      setSelectedTestId(null);
      setRevealedHintLevel(0);
      setErrorMsg(null);
    }
  };

  const challengeMutation = useMutation({
    mutationFn: async () => {
      const seq = ++requestSeqRef.current;
      const payload = {
        problem_id: selectedProblemId,
        source_code: sourceCode,
        test_count: testCount,
        seed,
        ai_analysis_enabled: aiEnabled,
        mistake_prioritization_enabled: mistakePrio,
        minimization_enabled: minimizationEnabled,
        validation_profile: validationProfile,
      };
      if (ASYNC_JOBS_ENABLED) {
        setAsyncStatus('Queuing validation job...');
        const idemKey =
          typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
            ? crypto.randomUUID()
            : `req_${Date.now()}`;
        const job = await api.submitAsyncValidationJob(payload, idemKey);
        const session = await pollAsyncJobUntilDone(job.job_id, (j) => {
          if (seq !== requestSeqRef.current) return;
          if (j.status === 'starting_worker') setAsyncStatus('Starting on-demand C++17 validation worker...');
          else if (j.status === 'running') setAsyncStatus('Running adversarial tests in isolated sandbox...');
          else if (j.status === 'queued') setAsyncStatus('Queued for validation worker...');
        });
        return { seq, session };
      }
      const session = await api.createValidationSession(payload);
      return { seq, session };
    },
    onSuccess: ({ seq, session }) => {
      setAsyncStatus(null);
      queryClient.invalidateQueries({ queryKey: ['dashboard-summary'] });
      queryClient.invalidateQueries({ queryKey: ['mistakes'] });
      queryClient.invalidateQueries({ queryKey: ['history'] });
      if (seq !== requestSeqRef.current || session.problem_id !== activeProblemRef.current) {
        return;
      }
      setErrorMsg(null);
      setActiveSession(session);
      setRevealedHintLevel(0);
      const firstFail = session.results?.find((r) => r.verdict === 'fail');
      setSelectedTestId(firstFail?.test_id || session.results?.[0]?.test_id || null);
    },
    onError: (err: unknown) => {
      setAsyncStatus(null);
      setErrorMsg(formatErrorForDisplay(err));
    },
  });

  const revalidateMutation = useMutation({
    mutationFn: async (sessionId: string) => {
      const seq = ++requestSeqRef.current;
      const res = await api.revalidateSession(sessionId, {
        source_code: sourceCode,
        test_count: testCount,
        seed,
        ai_analysis_enabled: aiEnabled,
        mistake_prioritization_enabled: mistakePrio,
        minimization_enabled: minimizationEnabled,
      });
      return { seq, res };
    },
    onSuccess: ({ seq, res }) => {
      queryClient.invalidateQueries({ queryKey: ['dashboard-summary'] });
      queryClient.invalidateQueries({ queryKey: ['mistakes'] });
      queryClient.invalidateQueries({ queryKey: ['history'] });
      if (seq !== requestSeqRef.current || res.new_session.problem_id !== activeProblemRef.current) {
        return;
      }
      setErrorMsg(null);
      setActiveSession(res.new_session);
      const firstFail = res.new_session.results?.find((r) => r.verdict === 'fail');
      setSelectedTestId(firstFail?.test_id || res.new_session.results?.[0]?.test_id || null);
    },
    onError: (err: unknown) => setErrorMsg(formatErrorForDisplay(err)),
  });

  const handleCopy = (label: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopiedText(label);
    setTimeout(() => setCopiedText(null), 1500);
  };

  const handleUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > 65536) {
      setErrorMsg('Uploaded file exceeds 64 KB limit.');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setSourceCode(String(reader.result || ''));
    reader.readAsText(file);
  };

  const selectedResult = activeSession?.results?.find((r) => r.test_id === selectedTestId);
  const isBusy = challengeMutation.isPending || revalidateMutation.isPending;

  if (loadingProblems) {
    return <div className="h-96 animate-pulse rounded-lg border border-border bg-surface" />;
  }

  return (
    <div className="space-y-4">
      {/* Top workspace split: Problem Spec + Code Editor */}
      <div className="grid gap-4 xl:grid-cols-12">
        {/* Panel A: Problem Specification */}
        <Surface className="flex flex-col p-4 xl:col-span-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <label htmlFor="problem-select" className="text-[11px] font-semibold uppercase tracking-wider text-ink-subtle">
              Benchmark Problem
            </label>
            {problem && (
              <span className="rounded border border-border-strong bg-elevated px-2 py-0.5 font-mono text-[10px] text-ink-muted">
                {problem.difficulty} · {formatCategory(problem.category)}
              </span>
            )}
          </div>

          <select
            id="problem-select"
            value={selectedProblemId}
            disabled={isBusy}
            onChange={(e) => handleSelectProblem(e.target.value)}
            className="mb-3 w-full rounded-md border border-border-strong bg-elevated px-3 py-2 text-xs font-medium text-ink focus:border-engine focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
          >
            {problems.map((p) => (
              <option key={p.problem_id} value={p.problem_id}>
                {p.title} ({p.problem_id})
              </option>
            ))}
          </select>

          {problem && (
            <div className="space-y-4 text-xs">
              <div>
                <h3 className="text-sm font-semibold text-ink">{problem.title}</h3>
                <p className="mt-1.5 leading-relaxed text-ink-muted">{problem.statement}</p>
              </div>

              <div className="grid gap-2 sm:grid-cols-2">
                <div className="rounded-md border border-border bg-elevated/50 p-2.5">
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                    Input Format
                  </div>
                  <p className="mt-1 text-[11px] text-ink-muted">{problem.input_format}</p>
                </div>
                <div className="rounded-md border border-border bg-elevated/50 p-2.5">
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                    Output Format
                  </div>
                  <p className="mt-1 text-[11px] text-ink-muted">{problem.output_format}</p>
                </div>
              </div>

              <div>
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                  Constraints
                </div>
                <ul className="space-y-1 font-mono text-[11px] text-ink-muted">
                  {problem.constraints.map((c) => (
                    <li key={c} className="flex items-center gap-2">
                      <span className="h-1 w-1 rounded-full bg-engine" /> {c}
                    </li>
                  ))}
                </ul>
              </div>

              <div>
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                  Ordinary Sample Cases
                </div>
                <div className="space-y-2">
                  {problem.sample_cases.map((s, idx) => (
                    <div key={idx} className="rounded-md border border-border bg-canvas p-2.5">
                      <div className="grid grid-cols-2 gap-2 font-mono text-[11px]">
                        <div>
                          <div className="text-[10px] text-ink-subtle">Input #{idx + 1}</div>
                          <pre className="mt-0.5 whitespace-pre-wrap text-ink">{s.input}</pre>
                        </div>
                        <div>
                          <div className="text-[10px] text-ink-subtle">Output #{idx + 1}</div>
                          <pre className="mt-0.5 whitespace-pre-wrap text-pass">{s.output}</pre>
                        </div>
                      </div>
                      {s.explanation && (
                        <p className="mt-1.5 border-t border-border/60 pt-1.5 text-[11px] text-ink-subtle">
                          {s.explanation}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </Surface>

        {/* Panel B + C + D: Editor & Validation Controls */}
        <Surface className="flex flex-col overflow-hidden xl:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-elevated/60 px-4 py-2.5">
            <div className="flex items-center gap-2">
              <span className="font-mono text-xs font-medium text-ink">solution.cpp</span>
              <span className="rounded border border-border-strong bg-surface px-1.5 py-0.5 font-mono text-[10px] text-ink-subtle">
                C++17
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <label className="ui-btn inline-flex cursor-pointer items-center gap-1 rounded border border-border-strong bg-surface px-2 py-1 text-[11px] text-ink-muted hover:text-ink">
                <Upload className="h-3 w-3" /> Upload
                <input type="file" accept=".cpp,.cc,.cxx,.h" onChange={handleUpload} className="hidden" />
              </label>
              <button
                type="button"
                onClick={() => handleCopy('code', sourceCode)}
                className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-surface px-2 py-1 text-[11px] text-ink-muted hover:text-ink"
              >
                <Copy className="h-3 w-3" /> {copiedText === 'code' ? 'Copied' : 'Copy'}
              </button>
              <button
                type="button"
                onClick={() => problem && setSourceCode(problem.flawed_candidate || '')}
                className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-surface px-2 py-1 text-[11px] text-ink-muted hover:text-ink"
              >
                <RotateCcw className="h-3 w-3" /> Reset Sample
              </button>
            </div>
          </div>

          <div className="h-[340px] w-full bg-canvas">
            <Editor
              height="340px"
              defaultLanguage="cpp"
              theme="vs-dark"
              value={sourceCode}
              onChange={(v) => setSourceCode(v ?? '')}
              options={{
                minimap: { enabled: false },
                fontSize: 13,
                fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, monospace',
                scrollBeyondLastLine: false,
                automaticLayout: true,
                padding: { top: 12, bottom: 12 },
              }}
            />
          </div>

          {/* Config + Action bar */}
          <div className="border-t border-border bg-elevated/40 p-4">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <label className="text-[11px] text-ink-muted">
                Test Count
                <input
                  type="number"
                  min={5}
                  max={32}
                  value={testCount}
                  onChange={(e) => setTestCount(Number(e.target.value) || 30)}
                  className="tabular-nums mt-1 w-full rounded border border-border-strong bg-canvas px-2 py-1.5 font-mono text-xs text-ink"
                />
              </label>
              <label className="text-[11px] text-ink-muted">
                Random Seed
                <input
                  type="number"
                  min={0}
                  value={seed}
                  onChange={(e) => setSeed(Number(e.target.value) || 0)}
                  className="tabular-nums mt-1 w-full rounded border border-border-strong bg-canvas px-2 py-1.5 font-mono text-xs text-ink"
                />
              </label>
              <label className="flex cursor-pointer items-center gap-2 pt-4 text-[11px] text-ink-muted">
                <input
                  type="checkbox"
                  checked={aiEnabled}
                  onChange={(e) => setAiEnabled(e.target.checked)}
                  className="rounded border-border-strong accent-ai"
                />
                AI Analysis
              </label>
              <label className="flex cursor-pointer items-center gap-2 pt-4 text-[11px] text-ink-muted">
                <input
                  type="checkbox"
                  checked={minimizationEnabled}
                  onChange={(e) => setMinimizationEnabled(e.target.checked)}
                  className="rounded border-border-strong accent-engine"
                />
                Shrink Counterexample
              </label>
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-ink-muted">
                <input
                  type="checkbox"
                  checked={mistakePrio}
                  onChange={(e) => setMistakePrio(e.target.checked)}
                  className="rounded border-border-strong accent-ai"
                />
                Prioritize strategies from Mistake Memory
              </label>

              <label className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                <span>Profile</span>
                <select
                  aria-label="Validation Profile"
                  value={validationProfile}
                  onChange={(e) => setValidationProfile(e.target.value as 'fast' | 'thorough')}
                  className="rounded border border-border-strong bg-canvas px-2 py-1 font-mono text-[11px] text-ink"
                >
                  <option value="fast">FAST (High-Signal)</option>
                  <option value="thorough">THOROUGH (Full Suite)</option>
                </select>
              </label>

              <div className="flex items-center gap-2">
                {activeSession && activeSession.problem_id === selectedProblemId && (
                  <button
                    type="button"
                    disabled={isBusy || !sourceCode.trim()}
                    onClick={() => revalidateMutation.mutate(activeSession.session_id)}
                    className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-surface px-3.5 py-2 text-xs font-medium text-ink hover:bg-elevated disabled:opacity-50"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${revalidateMutation.isPending ? 'animate-spin' : ''}`} />
                    Revalidate Revision
                  </button>
                )}
                <button
                  type="button"
                  disabled={isBusy || !selectedProblemId || !sourceCode.trim()}
                  onClick={() => challengeMutation.mutate()}
                  className="ui-btn inline-flex items-center gap-2 rounded-md border border-engine/60 bg-engine px-4 py-2 text-xs font-semibold text-canvas hover:bg-engine/90 disabled:opacity-50"
                >
                  {isBusy ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Play className="h-3.5 w-3.5 fill-current" />
                  )}
                  Challenge Solution
                </button>
              </div>
            </div>

            {asyncStatus && (
              <div className="mt-3 flex items-center gap-2 rounded-md border border-border-strong bg-elevated px-3 py-2 text-xs text-ink-muted">
                <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
                <span>{asyncStatus}</span>
              </div>
            )}

            {errorMsg && (
              <div className="mt-3 flex items-center gap-2 rounded-md border border-fail/40 bg-fail/10 px-3 py-2 text-xs text-fail">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                <span>{errorMsg}</span>
              </div>
            )}
          </div>
        </Surface>
      </div>

      {/* Results & Investigation Experience */}
      {activeSession && (
        <div className="space-y-4">
          {/* Verdict Banner + Execution Timeline */}
          <Surface className="p-4">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <VerdictBadge verdict={activeSession.verdict} />
                <SimulatedBadge isSimulated={activeSession.is_simulated} />
                <span className="font-mono text-[11px] text-ink-subtle">
                  {activeSession.session_id} · Rev #{activeSession.submission?.revision_number ?? 1}
                </span>
              </div>
              <div className="tabular-nums flex items-center gap-4 font-mono text-xs text-ink-muted">
                <span>Executed: <strong className="text-ink">{activeSession.summary_metrics.tests_executed ?? 0}</strong></span>
                <span className="text-pass">Passed: <strong>{activeSession.summary_metrics.tests_passed ?? 0}</strong></span>
                <span className="text-fail">Failed: <strong>{activeSession.summary_metrics.tests_failed ?? 0}</strong></span>
                <span>{activeSession.summary_metrics.duration_ms ?? '—'} ms</span>
              </div>
            </div>

            {/* Coarse-grained workflow stages */}
            <div className="mt-3 grid gap-2 sm:grid-cols-5">
              {activeSession.stages.map((st) => (
                <div
                  key={st.stage}
                  className="rounded-md border border-border bg-elevated/40 px-2.5 py-2 text-[11px]"
                >
                  <div className="flex items-center gap-1.5 font-medium text-ink">
                    {st.status === 'completed' ? (
                      <CheckCircle2 className="h-3.5 w-3.5 text-pass" />
                    ) : st.status === 'failed' ? (
                      <XCircle className="h-3.5 w-3.5 text-fail" />
                    ) : (
                      <AlertTriangle className="h-3.5 w-3.5 text-warn" />
                    )}
                    <span className="capitalize">{st.stage}</span>
                  </div>
                  <div className="mt-0.5 truncate text-[10px] text-ink-subtle" title={st.detail || st.label}>
                    {st.detail || st.label}
                  </div>
                </div>
              ))}
            </div>

            {activeSession.error && (
              <div className="mt-3 rounded-md border border-fail/40 bg-fail/10 p-3 text-xs text-fail">
                <strong>{String(activeSession.error.code || 'ERROR')}:</strong>{' '}
                {typeof activeSession.error.message === 'string'
                  ? activeSession.error.message
                  : formatErrorForDisplay(activeSession.error)}
              </div>
            )}
          </Surface>

          {/* Failing test explorer + Diff + Counterexample Reduction */}
          <div className="grid gap-4 lg:grid-cols-12">
            {/* Test list */}
            <Surface className="p-4 lg:col-span-4">
              <h3 className="mb-2.5 text-xs font-semibold uppercase tracking-wider text-ink-subtle">
                Test Explorer ({activeSession.results?.length ?? 0} shown)
              </h3>
              <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
                {(activeSession.results || []).map((r) => (
                  <button
                    key={r.test_id}
                    type="button"
                    onClick={() => setSelectedTestId(r.test_id)}
                    className={`ui-btn flex w-full items-center justify-between rounded-md border px-2.5 py-2 text-left text-xs ${
                      selectedTestId === r.test_id
                        ? 'border-engine/60 bg-engine/10 text-ink'
                        : 'border-border bg-elevated/40 text-ink-muted hover:bg-elevated'
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`h-2 w-2 rounded-full ${
                            r.verdict === 'pass' ? 'bg-pass' : r.verdict === 'fail' ? 'bg-fail' : 'bg-warn'
                          }`}
                        />
                        <span className="font-mono text-[11px] font-medium">{r.test_id}</span>
                      </div>
                      <div className="truncate pl-3.5 text-[10px] text-ink-subtle">{r.strategy_id}</div>
                    </div>
                    <ChevronRight className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
                  </button>
                ))}
              </div>
            </Surface>

            {/* Expected vs Actual + Reduction */}
            <Surface className="p-4 lg:col-span-8">
              {selectedResult ? (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold text-ink">
                        Case <span className="font-mono text-engine">{selectedResult.test_id}</span>
                      </h3>
                      <p className="text-[11px] text-ink-muted">
                        Strategy: <code className="font-mono text-ink">{selectedResult.strategy_id}</code> · {selectedResult.runtime_ms ?? '—'} ms
                      </p>
                    </div>
                    <span
                      className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                        selectedResult.verdict === 'pass'
                          ? 'border-pass/40 bg-pass/10 text-pass'
                          : selectedResult.verdict === 'fail'
                          ? 'border-fail/40 bg-fail/10 text-fail'
                          : 'border-warn/40 bg-warn/10 text-warn'
                      }`}
                    >
                      {selectedResult.verdict}
                    </span>
                  </div>

                  {selectedResult.counterexample && (
                    <div className="rounded-md border border-engine/30 bg-engine/5 p-3">
                      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-engine">Counterexample Reduction</span>
                        {selectedResult.counterexample.original_complexity != null &&
                          selectedResult.counterexample.reduced_complexity != null && (
                            <span className="tabular-nums font-mono text-[11px] text-ink-muted">
                              Complexity: {selectedResult.counterexample.original_complexity} →{' '}
                              <strong className="text-pass">
                                {selectedResult.counterexample.reduced_complexity}
                              </strong>{' '}
                              ({selectedResult.counterexample.reduction_attempts ?? 0} attempts)
                            </span>
                          )}
                      </div>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div>
                          <div className="mb-1 text-[10px] uppercase text-ink-subtle">Original Failing Input</div>
                          <pre className="overflow-x-auto rounded border border-border bg-canvas p-2 font-mono text-[11px] text-ink-muted">
                            {selectedResult.counterexample.original_input}
                          </pre>
                        </div>
                        <div>
                          <div className="mb-1 flex items-center justify-between text-[10px] uppercase text-pass">
                            <span>Reduced Failing Input</span>
                            <button
                              type="button"
                              onClick={() => handleCopy('ce', selectedResult.counterexample!.reduced_input)}
                              className="text-ink-subtle hover:text-ink"
                            >
                              {copiedText === 'ce' ? 'Copied' : 'Copy'}
                            </button>
                          </div>
                          <pre className="overflow-x-auto rounded border border-pass/40 bg-canvas p-2 font-mono text-[11px] text-pass">
                            {selectedResult.counterexample.reduced_input}
                          </pre>
                        </div>
                      </div>
                    </div>
                  )}

                  {!selectedResult.counterexample && (
                    <div>
                      <div className="mb-1 text-[10px] uppercase text-ink-subtle">Test Input</div>
                      <pre className="overflow-x-auto rounded border border-border bg-canvas p-2.5 font-mono text-[11px] text-ink">
                        {selectedResult.input_data || '(empty)'}
                      </pre>
                    </div>
                  )}

                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <div className="mb-1 text-[10px] font-semibold uppercase text-pass">Expected Output</div>
                      <pre className="overflow-x-auto rounded border border-pass/30 bg-canvas p-2.5 font-mono text-xs text-pass">
                        {selectedResult.expected_output ?? '—'}
                      </pre>
                    </div>
                    <div>
                      <div className="mb-1 text-[10px] font-semibold uppercase text-fail">Actual Output</div>
                      <pre
                        className={`overflow-x-auto rounded border bg-canvas p-2.5 font-mono text-xs ${
                          selectedResult.verdict === 'fail'
                            ? 'border-fail/40 text-fail'
                            : 'border-border text-ink'
                        }`}
                      >
                        {selectedResult.actual_output ?? '—'}
                      </pre>
                    </div>
                  </div>

                  {selectedResult.diagnostics && (
                    <p className="text-xs text-ink-muted">{selectedResult.diagnostics}</p>
                  )}
                </div>
              ) : (
                <p className="py-10 text-center text-xs text-ink-muted">
                  Select a test case from the left list to inspect evidence.
                </p>
              )}
            </Surface>
          </div>

          {/* AI Hypotheses + Evidence Explanation + Progressive Hints */}
          <div className="grid gap-4 lg:grid-cols-2">
            <Surface className="p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-ai" />
                  <h3 className="text-sm font-semibold text-ink">Assumption Analysis</h3>
                </div>
                <HypothesisBadge />
              </div>

              {activeSession.ai_analysis?.suspected_weaknesses?.length ? (
                <div className="space-y-2.5">
                  {activeSession.ai_analysis.suspected_weaknesses.map((w, idx) => (
                    <div key={idx} className="rounded-md border border-ai/30 bg-ai/5 p-3 text-xs">
                      <div className="font-medium text-ai">{formatCategory(w.category)}</div>
                      <p className="mt-1 text-ink-muted">{w.description}</p>
                      {w.suggested_strategy_id && (
                        <div className="mt-1.5 font-mono text-[10px] text-ink-subtle">
                          Suggested strategy: {w.suggested_strategy_id}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-ink-muted">
                  AI analysis was skipped or unavailable for this session. Deterministic validation still ran.
                </p>
              )}

              {activeSession.explanation && (
                <div className="mt-4 border-t border-border pt-3 text-xs">
                  <div className="font-semibold text-ink">Evidence Summary</div>
                  <p className="mt-1 text-ink-muted">{activeSession.explanation.what_failed}</p>
                  <p className="mt-1 text-ink-subtle">{activeSession.explanation.investigation_guidance}</p>
                </div>
              )}
            </Surface>

            <Surface className="p-4">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Lightbulb className="h-4 w-4 text-warn" />
                  <h3 className="text-sm font-semibold text-ink">Progressive Reasoning Hints</h3>
                </div>
                <span className="font-mono text-[10px] text-ink-subtle">
                  {revealedHintLevel} / {activeSession.explanation?.progressive_hints?.length ?? 0} revealed
                </span>
              </div>

              <div className="space-y-2.5">
                {(activeSession.explanation?.progressive_hints || []).map((h) => {
                  const unlocked = h.level <= revealedHintLevel;
                  return (
                    <div
                      key={h.level}
                      className={`rounded-md border p-3 text-xs ${
                        unlocked ? 'border-warn/30 bg-warn/5' : 'border-border bg-elevated/40'
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-ink">
                          Hint {h.level}: {h.title}
                        </span>
                        {!unlocked && h.level === revealedHintLevel + 1 && (
                          <button
                            type="button"
                            onClick={() => setRevealedHintLevel(h.level)}
                            className="ui-btn rounded border border-warn/40 bg-warn/10 px-2 py-0.5 text-[11px] font-medium text-warn hover:bg-warn/20"
                          >
                            Reveal Hint {h.level}
                          </button>
                        )}
                      </div>
                      {unlocked ? (
                        <p className="mt-1.5 text-ink-muted">{h.content}</p>
                      ) : (
                        <p className="mt-1 text-[11px] text-ink-subtle">
                          Try diagnosing the counterexample first before unlocking this hint.
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            </Surface>
          </div>
        </div>
      )}
    </div>
  );
}
