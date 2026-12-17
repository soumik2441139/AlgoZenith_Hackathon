import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  HelpCircle,
  ServerCrash,
  ShieldCheck,
  Terminal,
  XCircle,
} from 'lucide-react';

export type VerdictIntegrityState =
  | 'verified_failure'
  | 'no_failure_found'
  | 'partially_completed'
  | 'budget_exhausted'
  | 'inconclusive'
  | 'compilation_error'
  | 'infrastructure_error';

interface VerdictIntegrityBannerProps {
  verdict: VerdictIntegrityState | string;
  passedTests?: number;
  verifiedFailedTests?: number;
  referenceFailures?: number;
  infrastructureFailures?: number;
  unexecutedTests?: number;
  budgetExhaustedTests?: number;
  counterexampleVerified?: boolean;
  summary?: string;
}

const VERDICT_META: Record<
  VerdictIntegrityState,
  {
    title: string;
    defaultSummary: string;
    borderClass: string;
    bgClass: string;
    textClass: string;
    icon: typeof CheckCircle2;
  }
> = {
  verified_failure: {
    title: 'Verified Candidate Failure Found',
    defaultSummary:
      'An independently verified counterexample disproved the candidate against a successfully executed reference solution.',
    borderClass: 'border-fail/45',
    bgClass: 'bg-fail/10',
    textClass: 'text-fail',
    icon: XCircle,
  },
  no_failure_found: {
    title: 'Verified Correct (All Required Cases Conclusive)',
    defaultSummary:
      'Every required testcase completed conclusively with matching reference and candidate outputs.',
    borderClass: 'border-pass/45',
    bgClass: 'bg-pass/10',
    textClass: 'text-pass',
    icon: CheckCircle2,
  },
  partially_completed: {
    title: 'Partial Validation — Incomplete Coverage',
    defaultSummary:
      'Some testcases did not finish conclusively. Completed results are preserved; remaining cases must be resumed before declaring success.',
    borderClass: 'border-warn/45',
    bgClass: 'bg-warn/10',
    textClass: 'text-warn',
    icon: AlertTriangle,
  },
  budget_exhausted: {
    title: 'Budget Exhausted — Partial Validation',
    defaultSummary:
      'The workflow wall-time budget ended before all planned testcases completed. Completed results and verified counterexamples are preserved.',
    borderClass: 'border-warn/45',
    bgClass: 'bg-warn/10',
    textClass: 'text-warn',
    icon: Clock,
  },
  inconclusive: {
    title: 'Inconclusive Validation (Reference / Evidence Issue)',
    defaultSummary:
      'Reference execution failed or no conclusive differential evidence was established. CodeDNA never misclassifies this as a candidate failure or pass.',
    borderClass: 'border-warn/45',
    bgClass: 'bg-warn/10',
    textClass: 'text-warn',
    icon: HelpCircle,
  },
  compilation_error: {
    title: 'Compilation Error',
    defaultSummary:
      'The candidate C++17 source failed to compile in the isolated sandbox.',
    borderClass: 'border-fail/45',
    bgClass: 'bg-fail/10',
    textClass: 'text-fail',
    icon: Terminal,
  },
  infrastructure_error: {
    title: 'Execution Infrastructure Failure',
    defaultSummary:
      'The sandbox provider reported an infrastructure error before validation finished. This is not a candidate bug.',
    borderClass: 'border-fail/45',
    bgClass: 'bg-fail/10',
    textClass: 'text-fail',
    icon: ServerCrash,
  },
};

export function VerdictIntegrityBanner({
  verdict,
  passedTests,
  verifiedFailedTests,
  referenceFailures,
  infrastructureFailures,
  unexecutedTests,
  budgetExhaustedTests,
  counterexampleVerified,
  summary,
}: VerdictIntegrityBannerProps) {
  const key = (verdict in VERDICT_META ? verdict : 'inconclusive') as VerdictIntegrityState;
  const meta = VERDICT_META[key];
  const Icon = meta.icon;

  return (
    <div
      className={`rounded-lg border ${meta.borderClass} ${meta.bgClass} p-3.5 text-xs`}
      role="status"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className={`flex items-center gap-2 font-semibold ${meta.textClass}`}>
          <Icon className="h-4 w-4 shrink-0" />
          <span>{meta.title}</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {counterexampleVerified && (
            <span className="inline-flex items-center gap-1 rounded border border-fail/40 bg-fail/15 px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-fail">
              <ShieldCheck className="h-3 w-3" /> Counterexample Independently Verified
            </span>
          )}
          {key === 'verified_failure' &&
            ((unexecutedTests ?? 0) > 0 ||
              (budgetExhaustedTests ?? 0) > 0 ||
              (infrastructureFailures ?? 0) > 0) && (
              <span className="inline-flex items-center gap-1 rounded border border-warn/40 bg-warn/15 px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-warn">
                <AlertTriangle className="h-3 w-3" /> Partial Coverage
              </span>
            )}
        </div>
      </div>

      <p className="mt-1.5 text-ink-muted">{summary || meta.defaultSummary}</p>

      <div className="tabular-nums mt-2.5 flex flex-wrap items-center gap-3 border-t border-border/50 pt-2 font-mono text-[11px] text-ink-muted">
        <span className="text-pass">Passed: <strong>{passedTests ?? 0}</strong></span>
        <span className="text-fail">Verified Failed: <strong>{verifiedFailedTests ?? 0}</strong></span>
        <span className={(referenceFailures ?? 0) > 0 ? 'text-warn' : ''}>
          Ref Failures: <strong>{referenceFailures ?? 0}</strong>
        </span>
        <span className={(infrastructureFailures ?? 0) > 0 ? 'text-fail' : ''}>
          Infra Failures: <strong>{infrastructureFailures ?? 0}</strong>
        </span>
        <span className={(unexecutedTests ?? 0) > 0 ? 'text-warn' : ''}>
          Unexecuted: <strong>{unexecutedTests ?? 0}</strong>
        </span>
        {(budgetExhaustedTests ?? 0) > 0 && (
          <span className="text-warn">Budget Exhausted: <strong>{budgetExhaustedTests}</strong></span>
        )}
      </div>
    </div>
  );
}
