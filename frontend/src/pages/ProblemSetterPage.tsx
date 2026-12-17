import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Download,
  Loader2,
  Plus,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { api, ASYNC_JOBS_ENABLED, formatErrorForDisplay, pollAsyncJobUntilDone } from '../services/api';
import type { MutantInput, ValidationSession } from '../types/contracts';
import { EmptyState, formatCategory, SimulatedBadge, Surface } from '../components/Badges';

export function ProblemSetterPage() {
  const queryClient = useQueryClient();
  const { data: problems = [] } = useQuery({
    queryKey: ['problems'],
    queryFn: api.getProblems,
  });

  const [problemId, setProblemId] = useState('');
  const activeProblemRef = useRef('');
  const requestSeqRef = useRef(0);
  const nextCustomMutantRef = useRef(1);
  useEffect(() => {
    activeProblemRef.current = problemId;
  }, [problemId]);
  const [mutants, setMutants] = useState<MutantInput[]>([]);
  const [testCount, setTestCount] = useState(25);
  const [seed, setSeed] = useState(42);
  const [session, setSession] = useState<ValidationSession | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [asyncStatus, setAsyncStatus] = useState<string | null>(null);

  useEffect(() => {
    if (!problemId && problems.length > 0) {
      setProblemId(problems[0].problem_id);
      setMutants(problems[0].extra_mutants || []);
    }
  }, [problems, problemId]);

  const handleSelectProblem = (id: string) => {
    requestSeqRef.current += 1;
    setProblemId(id);
    const next = problems.find((p) => p.problem_id === id);
    setMutants(next?.extra_mutants || []);
    setSession(null);
    setErrorMsg(null);
  };

  const evaluateMutation = useMutation({
    mutationFn: async () => {
      const seq = ++requestSeqRef.current;
      const payload = {
        problem_id: problemId,
        mutants,
        test_count: testCount,
        seed,
        ai_analysis_enabled: true,
      };
      if (ASYNC_JOBS_ENABLED) {
        setAsyncStatus('Queuing mutation evaluation job...');
        const idemKey =
          typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
            ? crypto.randomUUID()
            : `ps_${Date.now()}`;
        const job = await api.submitAsyncTestSuiteJob(payload, idemKey);
        const res = await pollAsyncJobUntilDone(job.job_id, (j) => {
          if (seq !== requestSeqRef.current) return;
          if (j.status === 'starting_worker') setAsyncStatus('Starting on-demand C++17 validation worker...');
          else if (j.status === 'running') setAsyncStatus('Evaluating mutants in isolated sandbox...');
          else if (j.status === 'queued') setAsyncStatus('Queued for validation worker...');
        });
        return { seq, res };
      }
      const res = await api.evaluateTestSuite(payload);
      return { seq, res };
    },
    onSuccess: ({ seq, res }) => {
      setAsyncStatus(null);
      queryClient.invalidateQueries({ queryKey: ['dashboard-summary'] });
      queryClient.invalidateQueries({ queryKey: ['history'] });
      if (seq !== requestSeqRef.current || res.problem_id !== activeProblemRef.current) {
        return;
      }
      setErrorMsg(null);
      setSession(res);
    },
    onError: (err: unknown) => {
      setAsyncStatus(null);
      setErrorMsg(formatErrorForDisplay(err));
    },
  });

  const MAX_MUTANT_COUNT = 10;

  const addCustomMutant = () => {
    if (mutants.length >= MAX_MUTANT_COUNT) {
      setErrorMsg(`Maximum ${MAX_MUTANT_COUNT} mutants per evaluation (aligned with sandbox engine limit).`);
      return;
    }
    const seq = nextCustomMutantRef.current++;
    const suffix =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID().slice(0, 8)
        : `${Date.now().toString(36)}_${seq}`;
    const id = `m_custom_${suffix}`;
    setMutants([
      ...mutants,
      {
        mutant_id: id,
        name: `Custom Mutant #${seq}`,
        category: 'unclassified_failure',
        source_code: '#include <iostream>\nusing namespace std;\nint main(){cout<<0<<\'\\n\';return 0;}',
      },
    ]);
  };

  const report = session?.mutation_report;

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-border-strong bg-gradient-to-r from-surface via-surface-subtle to-elevated p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-engine">
              <ShieldAlert className="h-3.5 w-3.5" /> Problem Setter Mode
            </div>
            <h2 className="mt-1 text-base font-semibold tracking-tight text-ink">
              Adversarial Test Laboratory
            </h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              Evaluate how effectively your test suite detects intentionally incorrect solutions.
            </p>
          </div>
          <span className="rounded border border-border-strong bg-canvas px-2.5 py-1 font-mono text-[11px] text-ink-muted">
            Max {MAX_MUTANT_COUNT} mutants · C++17 Sandbox
          </span>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-12">
        {/* Controls */}
        <Surface className="p-4 lg:col-span-5">
          <h2 className="text-sm font-semibold text-ink">Test-Suite Evaluation Setup</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Select a benchmark problem and evaluate generated adversarial tests against known incorrect solutions.
          </p>

          <label className="mt-4 block text-[11px] font-semibold uppercase tracking-wider text-ink-subtle">
            Problem
            <select
              value={problemId}
              disabled={evaluateMutation.isPending}
              onChange={(e) => handleSelectProblem(e.target.value)}
              className="mt-1 w-full rounded-md border border-border-strong bg-elevated px-3 py-2 text-xs text-ink disabled:cursor-not-allowed disabled:opacity-60"
            >
              {problems.map((p) => (
                <option key={p.problem_id} value={p.problem_id}>
                  {p.title} ({p.problem_id})
                </option>
              ))}
            </select>
          </label>

          <div className="mt-3 grid grid-cols-2 gap-3">
            <label className="text-[11px] text-ink-muted">
              Test Budget
              <input
                type="number"
                min={5}
                max={32}
                value={testCount}
                onChange={(e) => setTestCount(Number(e.target.value) || 25)}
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

          <button
            type="button"
            disabled={evaluateMutation.isPending || mutants.length === 0}
            onClick={() => evaluateMutation.mutate()}
            className="split-cap-btn mt-4 flex w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline disabled:opacity-50"
          >
            <span
              aria-hidden="true"
              className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline"
            >
              {evaluateMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <span className="cap-arrow inline-block">→</span>
              )}
            </span>
            <span className="flex flex-1 items-center justify-center bg-light-primary px-4 py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
              Evaluate Test Suite Against {mutants.length} Mutants
            </span>
          </button>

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
        </Surface>

        {/* Mutant list */}
        <Surface className="p-4 lg:col-span-7">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-ink">Registered Mutants ({mutants.length})</h2>
            <button
              type="button"
              onClick={addCustomMutant}
              className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-elevated px-2.5 py-1 text-xs text-ink hover:bg-border"
            >
              <Plus className="h-3.5 w-3.5" /> Add Mutant
            </button>
          </div>

          <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
            {mutants.map((m, idx) => (
              <div key={m.mutant_id} className="rounded-md border border-border bg-elevated/50 p-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-xs font-medium text-ink">{m.name}</div>
                    <div className="font-mono text-[10px] text-ink-subtle">
                      {m.mutant_id} · {formatCategory(m.category)}
                    </div>
                  </div>
                  <button
                    type="button"
                    aria-label={`Remove ${m.name}`}
                    onClick={() => setMutants(mutants.filter((_, i) => i !== idx))}
                    className="rounded p-1 text-ink-subtle hover:bg-fail/10 hover:text-fail"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
                <textarea
                  value={m.source_code}
                  onChange={(e) => {
                    const next = [...mutants];
                    next[idx] = { ...next[idx], source_code: e.target.value };
                    setMutants(next);
                  }}
                  rows={2}
                  className="mt-2 w-full rounded border border-border bg-canvas px-2 py-1 font-mono text-[11px] text-ink-muted focus:border-engine focus:outline-none"
                />
              </div>
            ))}
          </div>
        </Surface>
      </div>

      {/* Results & Matrix */}
      {!report ? (
        <EmptyState
          icon={<ShieldAlert className="h-8 w-8" />}
          title="No mutation evaluation run yet"
          description="Click Evaluate Test Suite to compute detection rate and inspect the test-to-mutant matrix."
        />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold text-ink">Mutation Detection Results</span>
              <SimulatedBadge isSimulated={report.is_simulated} />
            </div>
            <div className="flex items-center gap-2">
              {(['json', 'txt', 'md'] as const).map((fmt) => (
                <a
                  key={fmt}
                  href={api.exportUrl(session.session_id, fmt)}
                  className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-elevated px-2.5 py-1 text-[11px] font-medium uppercase text-ink hover:bg-border"
                >
                  <Download className="h-3 w-3" /> {fmt}
                </a>
              ))}
            </div>
          </div>

          {(report.complete === false || report.executable_mutants === 0 || (report.inconclusive_mutants ?? 0) > 0 || report.mutation_detection_rate_available === false) && (
            <div className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-warn">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <strong>Incomplete / Inconclusive Evaluation:</strong>{' '}
                {report.executable_mutants === 0
                  ? 'Zero executable mutants compiled cleanly; mutation detection rate is unavailable.'
                  : report.complete === false
                  ? 'Validation engine did not finish all mutant evaluations within budget.'
                  : 'Some or all mutants could not be conclusively evaluated.'}{' '}
                Inconclusive mutants: {report.inconclusive_mutants ?? 0}.
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            {[
              {
                label: 'Detection Rate',
                value:
                  report.mutation_detection_rate_available === false || report.mutation_detection_rate === null
                    ? 'N/A'
                    : `${report.mutation_detection_rate}%`,
                tone:
                  report.mutation_detection_rate_available === false || report.mutation_detection_rate === null
                    ? 'text-warn'
                    : 'text-engine',
              },
              { label: 'Detected', value: report.detected_mutants, tone: 'text-pass' },
              { label: 'Surviving', value: report.surviving_mutants, tone: report.surviving_mutants > 0 ? 'text-fail' : 'text-ink' },
              { label: 'Inconclusive', value: report.inconclusive_mutants ?? 0, tone: (report.inconclusive_mutants ?? 0) > 0 ? 'text-warn' : 'text-ink' },
              { label: 'Compile Invalid', value: report.compilation_invalid_mutants, tone: 'text-warn' },
            ].map((k) => (
              <Surface key={k.label} className="p-3">
                <div className="text-[11px] text-ink-muted">{k.label}</div>
                <div className={`tabular-nums mt-1 font-mono text-xl font-semibold ${k.tone}`}>{k.value}</div>
              </Surface>
            ))}
          </div>

          {/* Test-to-Mutant Matrix */}
          <Surface className="p-4">
            <h3 className="mb-3 text-sm font-semibold text-ink">Test-to-Mutant Detection Matrix</h3>
            <div className="hidden overflow-x-auto md:block">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-ink-subtle">
                    <th className="py-2 pr-3">Test Case</th>
                    <th className="py-2 pr-3">Strategy</th>
                    {report.mutants.map((m) => (
                      <th key={m.mutant_id} className="px-2 py-2 text-center" title={m.name}>
                        <div className="font-mono text-[10px] text-ink-muted">{m.mutant_id}</div>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {report.matrix.map((row) => (
                    <tr key={row.test_id} className="hover:bg-elevated/40">
                      <td className="py-2 pr-3 font-mono text-[11px] text-engine">{row.test_id}</td>
                      <td className="py-2 pr-3 text-[11px] text-ink-muted">{row.strategy_id}</td>
                      {report.mutants.map((m) => {
                        const cell = row.cells[m.mutant_id];
                        return (
                          <td key={m.mutant_id} className="px-2 py-2 text-center">
                            {cell === 'detected' ? (
                              <span
                                title="Mutant killed by this test"
                                className="inline-block rounded border border-fail/40 bg-fail/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-fail"
                              >
                                KILLED
                              </span>
                            ) : cell === 'not_executed' ? (
                              <span
                                title="Compilation invalid — not executed"
                                className="inline-block rounded border border-warn/40 bg-warn/10 px-2 py-0.5 font-mono text-[10px] text-warn"
                              >
                                N/A
                              </span>
                            ) : (
                              <span
                                title="No discrepancy detected"
                                className="inline-block rounded border border-border bg-elevated px-2 py-0.5 font-mono text-[10px] text-ink-subtle"
                              >
                                PASS
                              </span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Mobile Stitch Mutant Summary Cards (< md) */}
            <div className="space-y-2.5 md:hidden">
              {report.mutants.map((m) => {
                const killedBy = report.matrix
                  .filter((row) => row.cells[m.mutant_id] === 'detected')
                  .map((row) => row.test_id);
                const isKilled = killedBy.length > 0;
                return (
                  <div
                    key={m.mutant_id}
                    className="border-2 border-light-outline bg-light-surface-container-low p-3 dark:border-dark-outline dark:bg-dark-background"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-xs font-bold text-ink">
                        {m.mutant_id} · {m.name}
                      </span>
                      <span
                        className={`shrink-0 border px-2 py-0.5 font-mono text-[10px] font-bold uppercase ${
                          isKilled
                            ? 'border-fail bg-fail/15 text-fail'
                            : 'border-warn bg-warn/15 text-warn'
                        }`}
                      >
                        {isKilled ? 'KILLED' : 'SURVIVED'}
                      </span>
                    </div>
                    <div className="mt-1.5 font-mono text-[11px] text-ink-muted">
                      {isKilled
                        ? `Detected by ${killedBy.length} test(s): ${killedBy.slice(0, 3).join(', ')}`
                        : 'Survived all generated tests'}
                    </div>
                  </div>
                );
              })}
            </div>
            {report.diagnostics && (
              <p className="mt-3 text-[11px] text-ink-subtle">{report.diagnostics}</p>
            )}
          </Surface>
        </div>
      )}
    </div>
  );
}
