import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Editor from '@monaco-editor/react';
import {
  AlertTriangle,
  ChevronRight,
  Copy,
  Lightbulb,
  Loader2,
  Maximize2,
  Minimize2,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Upload,
  WrapText,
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
import { VerdictIntegrityBanner } from '../components/validation/VerdictIntegrityBanner';
import { ExecutionTimingBar } from '../components/validation/ExecutionTimingBar';
import { CounterexampleReductionCard } from '../components/validation/CounterexampleReductionCard';
import { OutputDiffView } from '../components/validation/OutputDiffView';
import { ComputationalPipeline } from '../components/validation/ComputationalPipeline';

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
  const [editorMinimap, setEditorMinimap] = useState<boolean>(false);
  const [editorWordWrap, setEditorWordWrap] = useState<boolean>(false);
  const [editorFontSize, setEditorFontSize] = useState<number>(13);
  const [editorFullscreen, setEditorFullscreen] = useState<boolean>(false);
  const [testFilter, setTestFilter] = useState<'all' | 'pass' | 'fail' | 'inconclusive'>('all');
  const [testSearch, setTestSearch] = useState<string>('');
  const [rightTab, setRightTab] = useState<'config' | 'strategies' | 'ai'>('config');
  const [showLeftPane, setShowLeftPane] = useState<boolean>(true);
  const [showRightPane, setShowRightPane] = useState<boolean>(true);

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
      {/* Cursor-inspired 3-pane IDE layout: Left Problem Spec | Center Monaco Editor | Right Tabbed Intelligence */}
      <div className="grid gap-3 xl:grid-cols-12">
        {/* LEFT PANE: Problem Specification */}
        {showLeftPane && (
          <Surface className="flex max-h-[540px] flex-col overflow-y-auto p-3.5 xl:col-span-3">
            <div className="mb-2.5 flex items-center justify-between gap-2">
              <label htmlFor="problem-select" className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                Problem Spec
              </label>
              <button
                type="button"
                onClick={() => setShowLeftPane(false)}
                className="font-mono text-[10px] text-ink-subtle hover:text-ink"
                title="Collapse problem panel"
              >
                Hide
              </button>
            </div>

            <select
              id="problem-select"
              value={selectedProblemId}
              disabled={isBusy}
              onChange={(e) => handleSelectProblem(e.target.value)}
              className="mb-3 w-full rounded-md border border-border-strong bg-elevated px-2.5 py-1.5 text-xs font-medium text-ink focus:border-engine focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
            >
              {problems.map((p) => (
                <option key={p.problem_id} value={p.problem_id}>
                  {p.title} ({p.problem_id})
                </option>
              ))}
            </select>

            {problem && (
              <div className="space-y-3 text-xs">
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <h3 className="text-sm font-semibold text-ink">{problem.title}</h3>
                    <span className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                      {problem.difficulty}
                    </span>
                  </div>
                  <p className="mt-1.5 leading-relaxed text-ink-muted">{problem.statement}</p>
                </div>

                <details open className="rounded-md border border-border-subtle bg-canvas/70 p-2.5">
                  <summary className="cursor-pointer font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                    Input / Output & Constraints
                  </summary>
                  <div className="mt-2 space-y-2 text-[11px] text-ink-muted">
                    <div>
                      <span className="font-semibold text-ink">Input:</span> {problem.input_format}
                    </div>
                    <div>
                      <span className="font-semibold text-ink">Output:</span> {problem.output_format}
                    </div>
                    <ul className="space-y-1 border-t border-border-subtle pt-1.5 font-mono text-[11px]">
                      {problem.constraints.map((c) => (
                        <li key={c} className="flex items-center gap-1.5">
                          <span className="h-1 w-1 rounded-full bg-engine" /> {c}
                        </li>
                      ))}
                    </ul>
                  </div>
                </details>

                <details open className="rounded-md border border-border-subtle bg-canvas/70 p-2.5">
                  <summary className="cursor-pointer font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                    Official Samples ({problem.sample_cases.length})
                  </summary>
                  <div className="mt-2 space-y-2">
                    {problem.sample_cases.map((s, idx) => (
                      <div key={idx} className="rounded border border-border bg-surface-subtle p-2">
                        <div className="grid grid-cols-2 gap-2 font-mono text-[11px]">
                          <div>
                            <div className="text-[10px] text-ink-subtle">In #{idx + 1}</div>
                            <pre className="mt-0.5 whitespace-pre-wrap text-ink">{s.input}</pre>
                          </div>
                          <div>
                            <div className="text-[10px] text-ink-subtle">Out #{idx + 1}</div>
                            <pre className="mt-0.5 whitespace-pre-wrap text-pass">{s.output}</pre>
                          </div>
                        </div>
                        {s.explanation && (
                          <p className="mt-1.5 border-t border-border-subtle pt-1 text-[10px] text-ink-subtle">
                            {s.explanation}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                </details>
              </div>
            )}
          </Surface>
        )}

        {/* CENTER PANE: Monaco Code Editor */}
        <Surface
          className={`flex flex-col overflow-hidden ${
            editorFullscreen
              ? 'fixed inset-4 z-40 shadow-2xl'
              : showLeftPane && showRightPane
              ? 'xl:col-span-6'
              : showLeftPane || showRightPane
              ? 'xl:col-span-9'
              : 'xl:col-span-12'
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface-subtle px-3 py-2">
            <div className="flex items-center gap-2">
              {!showLeftPane && (
                <button
                  type="button"
                  onClick={() => setShowLeftPane(true)}
                  className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink-muted hover:text-ink"
                >
                  + Spec
                </button>
              )}
              <span className="border-b-2 border-engine pb-0.5 font-mono text-xs font-medium text-ink">
                solution.cpp
              </span>
              <span className="rounded border border-engine/30 bg-engine/10 px-1.5 py-0.5 font-mono text-[10px] text-engine">
                C++17
              </span>
              {!showRightPane && (
                <button
                  type="button"
                  onClick={() => setShowRightPane(true)}
                  className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink-muted hover:text-ink"
                >
                  + Intelligence
                </button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                title="Decrease font size"
                onClick={() => setEditorFontSize((s) => Math.max(11, s - 1))}
                className="ui-btn rounded border border-border-strong bg-surface px-1.5 py-1 font-mono text-[10px] text-ink-muted hover:text-ink"
              >
                A-
              </button>
              <button
                type="button"
                title="Increase font size"
                onClick={() => setEditorFontSize((s) => Math.min(20, s + 1))}
                className="ui-btn rounded border border-border-strong bg-surface px-1.5 py-1 font-mono text-[10px] text-ink-muted hover:text-ink"
              >
                A+
              </button>
              <button
                type="button"
                title="Toggle word wrap"
                onClick={() => setEditorWordWrap((w) => !w)}
                className={`ui-btn inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] ${
                  editorWordWrap
                    ? 'border-engine/50 bg-engine/10 text-engine'
                    : 'border-border-strong bg-surface text-ink-muted hover:text-ink'
                }`}
              >
                <WrapText className="h-3 w-3" /> Wrap
              </button>
              <button
                type="button"
                title="Toggle minimap"
                onClick={() => setEditorMinimap((m) => !m)}
                className={`ui-btn rounded border px-2 py-1 text-[11px] ${
                  editorMinimap
                    ? 'border-engine/50 bg-engine/10 text-engine'
                    : 'border-border-strong bg-surface text-ink-muted hover:text-ink'
                }`}
              >
                Map
              </button>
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
                onClick={() => {
                  if (problem && window.confirm('Reset editor to the problem sample candidate?')) {
                    setSourceCode(problem.flawed_candidate || '');
                  }
                }}
                className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-surface px-2 py-1 text-[11px] text-ink-muted hover:text-ink"
              >
                <RotateCcw className="h-3 w-3" /> Reset
              </button>
              <button
                type="button"
                title={editorFullscreen ? 'Exit fullscreen' : 'Fullscreen editor'}
                onClick={() => setEditorFullscreen((f) => !f)}
                className="ui-btn inline-flex items-center rounded border border-border-strong bg-surface p-1 text-ink-muted hover:text-ink"
              >
                {editorFullscreen ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
              </button>
            </div>
          </div>

          <div className={`${editorFullscreen ? 'flex-1 min-h-[420px]' : 'h-[468px]'} w-full bg-canvas`}>
            <Editor
              height={editorFullscreen ? '100%' : '468px'}
              defaultLanguage="cpp"
              theme="vs-dark"
              value={sourceCode}
              onChange={(v) => setSourceCode(v ?? '')}
              options={{
                minimap: { enabled: editorMinimap },
                wordWrap: editorWordWrap ? 'on' : 'off',
                fontSize: editorFontSize,
                fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, monospace',
                scrollBeyondLastLine: false,
                automaticLayout: true,
                renderLineHighlight: 'all',
                bracketPairColorization: { enabled: true },
                padding: { top: 12, bottom: 12 },
              }}
            />
          </div>

          {/* Cursor-style IDE Status Bar */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border bg-canvas px-3 py-1 font-mono text-[10px] text-ink-subtle">
            <div className="flex items-center gap-2">
              <span className="text-engine">CodeDNA</span>
              <span>›</span>
              <span>{problem?.problem_id || 'workspace'}</span>
              <span>›</span>
              <span className="text-ink-muted">solution.cpp</span>
            </div>
            <div className="tabular-nums flex items-center gap-3">
              <span>{sourceCode.split('\n').length} lines</span>
              <span>UTF-8</span>
              <span className="text-engine">C++17</span>
            </div>
          </div>
        </Surface>

        {/* RIGHT PANE: Tabbed AI Intelligence, Test Strategies & Execution Config */}
        {showRightPane && !editorFullscreen && (
          <Surface className="flex max-h-[540px] flex-col overflow-hidden xl:col-span-3">
            <div className="flex items-center justify-between border-b border-border bg-surface-subtle px-2 py-1.5">
              <div className="flex items-center gap-1">
                {(
                  [
                    { id: 'config', label: 'Config' },
                    { id: 'strategies', label: 'Strategies' },
                    { id: 'ai', label: 'AI Analysis' },
                  ] as const
                ).map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setRightTab(t.id)}
                    className={`rounded px-2 py-1 text-[11px] font-medium transition-colors ${
                      rightTab === t.id
                        ? 'bg-elevated text-ink border border-border-strong'
                        : 'text-ink-muted hover:text-ink'
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => setShowRightPane(false)}
                className="px-1 font-mono text-[10px] text-ink-subtle hover:text-ink"
                title="Collapse intelligence panel"
              >
                Hide
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-3.5 text-xs">
              {rightTab === 'config' && (
                <div className="space-y-3">
                  <label className="block text-[11px] text-ink-muted">
                    Validation Profile
                    <select
                      aria-label="Validation Profile"
                      value={validationProfile}
                      onChange={(e) => setValidationProfile(e.target.value as 'fast' | 'thorough')}
                      className="mt-1 w-full rounded border border-border-strong bg-canvas px-2 py-1.5 font-mono text-[11px] text-ink"
                    >
                      <option value="fast">FAST (High-Signal)</option>
                      <option value="thorough">THOROUGH (Full Suite)</option>
                    </select>
                  </label>
                  <div className="grid grid-cols-2 gap-2.5">
                    <label className="text-[11px] text-ink-muted">
                      Test Budget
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
                  </div>
                  <div className="space-y-2 border-t border-border-subtle pt-2.5">
                    <label className="flex cursor-pointer items-center gap-2 text-[11px] text-ink-muted">
                      <input
                        type="checkbox"
                        checked={aiEnabled}
                        onChange={(e) => setAiEnabled(e.target.checked)}
                        className="rounded border-border-strong accent-ai"
                      />
                      AI Analysis & Explanations
                    </label>
                    <label className="flex cursor-pointer items-center gap-2 text-[11px] text-ink-muted">
                      <input
                        type="checkbox"
                        checked={minimizationEnabled}
                        onChange={(e) => setMinimizationEnabled(e.target.checked)}
                        className="rounded border-border-strong accent-engine"
                      />
                      Shrink Counterexample
                    </label>
                    <label className="flex cursor-pointer items-center gap-2 text-[11px] text-ink-muted">
                      <input
                        type="checkbox"
                        checked={mistakePrio}
                        onChange={(e) => setMistakePrio(e.target.checked)}
                        className="rounded border-border-strong accent-ai"
                      />
                      Prioritize Mistake Memory
                    </label>
                  </div>
                </div>
              )}

              {rightTab === 'strategies' && (
                <div className="space-y-2">
                  <div className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
                    Registered Problem Strategies
                  </div>
                  {(activeSession?.ai_analysis?.recommended_strategies?.length
                    ? activeSession.ai_analysis.recommended_strategies
                    : problem?.default_strategies || []
                  ).map((st) => (
                    <div
                      key={st.strategy_id}
                      className="rounded-md border border-border bg-canvas/80 p-2.5"
                    >
                      <div className="flex items-center justify-between gap-1.5">
                        <span className="font-mono text-[11px] font-medium text-engine">
                          {st.strategy_id}
                        </span>
                        <span className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[9px] text-ink-subtle">
                          P{st.priority}
                        </span>
                      </div>
                      <p className="mt-1 text-[11px] text-ink-muted">{st.description}</p>
                    </div>
                  ))}
                  {!problem?.default_strategies?.length && (
                    <p className="text-[11px] text-ink-subtle">
                      Select a problem to view its adversarial test strategies.
                    </p>
                  )}
                </div>
              )}

              {rightTab === 'ai' && (
                <div className="space-y-2.5">
                  {activeSession?.ai_analysis ? (
                    <>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <HypothesisBadge />
                        <span className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                          {activeSession.ai_analysis.provider || 'deterministic'}
                        </span>
                      </div>
                      <p className="leading-relaxed text-ink-muted">
                        {activeSession.ai_analysis.summary}
                      </p>
                      {activeSession.ai_analysis.suspected_weaknesses.map((w, idx) => (
                        <div key={idx} className="rounded-md border border-ai/30 bg-ai/5 p-2.5">
                          <div className="font-semibold text-ink">{formatCategory(w.category)}</div>
                          <p className="mt-1 text-[11px] text-ink-muted">{w.description}</p>
                        </div>
                      ))}
                    </>
                  ) : (
                    <div className="rounded-md border border-border-subtle bg-canvas/70 p-3 text-[11px] text-ink-muted">
                      Run <strong className="text-ink">Challenge Solution</strong> to generate evidence-grounded AI hypotheses. AI observations are always labeled separately from verified execution results.
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Primary Execution Action Footer */}
            <div className="space-y-2 border-t border-border bg-surface-subtle p-3">
              <button
                type="button"
                disabled={isBusy || !selectedProblemId || !sourceCode.trim()}
                onClick={() => challengeMutation.mutate()}
                className="split-cap-btn flex w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline disabled:opacity-50"
              >
                <span
                  aria-hidden="true"
                  className="flex w-9 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline"
                >
                  {isBusy ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <span className="cap-arrow inline-block">→</span>
                  )}
                </span>
                <span className="flex flex-1 items-center justify-center gap-2 bg-light-primary px-3 py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                  Challenge Solution
                </span>
              </button>

              {activeSession && activeSession.problem_id === selectedProblemId && (
                <button
                  type="button"
                  disabled={isBusy || !sourceCode.trim()}
                  onClick={() => revalidateMutation.mutate(activeSession.session_id)}
                  className="ui-btn flex w-full items-center justify-center gap-1.5 rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs font-medium text-ink hover:bg-hover disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${revalidateMutation.isPending ? 'animate-spin' : ''}`} />
                  Revalidate Revision
                </button>
              )}

              {asyncStatus && (
                <div className="flex items-center gap-2 rounded border border-border-strong bg-elevated px-2.5 py-1.5 text-[11px] text-ink-muted">
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-engine" />
                  <span>{asyncStatus}</span>
                </div>
              )}

              {errorMsg && (
                <div className="flex items-center gap-2 rounded border border-fail/40 bg-fail/10 px-2.5 py-1.5 text-[11px] text-fail">
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>{errorMsg}</span>
                </div>
              )}
            </div>
          </Surface>
        )}
      </div>

      {/* Results & Investigation Experience */}
      {activeSession && (
        <div className="space-y-4">
          {/* Verdict Banner + Execution Timeline */}
          <Surface className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <VerdictBadge verdict={activeSession.verdict} />
                <SimulatedBadge isSimulated={activeSession.is_simulated} />
                <span className="font-mono text-[11px] text-ink-subtle">
                  {activeSession.session_id} · Rev #{activeSession.submission?.revision_number ?? 1}
                </span>
              </div>
              <div className="tabular-nums flex flex-wrap items-center gap-4 font-mono text-xs text-ink-muted">
                <span>Executed: <strong className="text-ink">{activeSession.summary_metrics.tests_executed ?? 0}</strong></span>
                <span className="text-pass">Passed: <strong>{activeSession.summary_metrics.tests_passed ?? 0}</strong></span>
                <span className="text-fail">Verified Failed: <strong>{activeSession.summary_metrics.tests_failed ?? 0}</strong></span>
                {(activeSession.summary_metrics.tests_inconclusive ?? 0) > 0 && (
                  <span className="text-warn">Inconclusive: <strong>{activeSession.summary_metrics.tests_inconclusive}</strong></span>
                )}
                <span>{activeSession.summary_metrics.duration_ms ?? '—'} ms</span>
              </div>
            </div>

            <VerdictIntegrityBanner
              verdict={
                activeSession.verdict === 'verified_failure_found' &&
                (activeSession.summary_metrics.counterexample_verified ??
                  (activeSession.summary_metrics.tests_failed ?? 0) > 0)
                  ? 'verified_failure'
                  : (activeSession.summary_metrics.tests_budget_exhausted ?? 0) > 0
                  ? 'budget_exhausted'
                  : activeSession.workflow_status === 'partially_completed' ||
                    (activeSession.summary_metrics.tests_unexecuted ?? 0) > 0
                  ? 'partially_completed'
                  : activeSession.verdict === 'no_failure_found'
                  ? 'no_failure_found'
                  : activeSession.verdict === 'compilation_error'
                  ? 'compilation_error'
                  : activeSession.verdict === 'infrastructure_failure'
                  ? 'infrastructure_error'
                  : 'inconclusive'
              }
              passedTests={activeSession.summary_metrics.tests_passed ?? 0}
              verifiedFailedTests={activeSession.summary_metrics.tests_failed ?? 0}
              referenceFailures={activeSession.summary_metrics.tests_reference_failed ?? 0}
              infrastructureFailures={activeSession.summary_metrics.tests_infrastructure_failed ?? 0}
              unexecutedTests={activeSession.summary_metrics.tests_unexecuted ?? 0}
              budgetExhaustedTests={activeSession.summary_metrics.tests_budget_exhausted ?? 0}
              counterexampleVerified={
                activeSession.summary_metrics.counterexample_verified === true
              }
            />

            <ExecutionTimingBar
              passed={activeSession.summary_metrics.tests_passed ?? 0}
              failed={activeSession.summary_metrics.tests_failed ?? 0}
              inconclusive={activeSession.summary_metrics.tests_inconclusive ?? 0}
              unexecuted={activeSession.summary_metrics.tests_unexecuted ?? 0}
              durationMs={activeSession.summary_metrics.duration_ms}
            />

            {/* Connected SVG Computational Pipeline */}
            <div className="mt-3">
              <ComputationalPipeline stages={activeSession.stages} />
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
              <div className="mb-2.5 flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-subtle">
                  Test Explorer ({activeSession.results?.length ?? 0})
                </h3>
                <div className="inline-flex rounded border border-border bg-canvas p-0.5 font-mono text-[10px]">
                  {(['all', 'fail', 'pass', 'inconclusive'] as const).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setTestFilter(f)}
                      className={`rounded px-1.5 py-0.5 capitalize ${
                        testFilter === f ? 'bg-elevated text-ink' : 'text-ink-subtle hover:text-ink'
                      }`}
                    >
                      {f === 'inconclusive' ? 'Inc' : f}
                    </button>
                  ))}
                </div>
              </div>
              <input
                type="text"
                value={testSearch}
                onChange={(e) => setTestSearch(e.target.value)}
                placeholder="Filter by test ID or strategy..."
                className="mb-2.5 w-full rounded border border-border-strong bg-canvas px-2.5 py-1 text-[11px] text-ink placeholder:text-ink-subtle"
              />
              <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
                {(activeSession.results || [])
                  .filter((r) => {
                    if (testFilter !== 'all' && r.verdict !== testFilter) return false;
                    const q = testSearch.trim().toLowerCase();
                    if (!q) return true;
                    return (
                      r.test_id.toLowerCase().includes(q) ||
                      r.strategy_id.toLowerCase().includes(q)
                    );
                  })
                  .map((r) => (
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
                    <CounterexampleReductionCard
                      originalInput={selectedResult.input_data}
                      counterexample={selectedResult.counterexample}
                    />
                  )}

                  {selectedResult.counterexample && (
                    <div className="hidden rounded-md border border-engine/30 bg-engine/5 p-3">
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

                  <OutputDiffView
                    expected={selectedResult.expected_output}
                    actual={selectedResult.actual_output}
                  />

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
