import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowRight,
  Brain,
  CheckCircle2,
  Code2,
  FlaskConical,
  RefreshCw,
  ShieldAlert,
  Terminal,
  XCircle,
} from 'lucide-react';
import {
  Bar,
  BarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api, formatErrorForDisplay } from '../services/api';
import { EmptyState, formatCategory, SimulatedBadge, Surface, VerdictBadge } from '../components/Badges';

export function OverviewPage() {
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ['dashboard-summary'],
    queryFn: api.getDashboardSummary,
  });

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-24 animate-pulse rounded-lg border border-border bg-surface" />
          ))}
        </div>
        <div className="h-64 animate-pulse rounded-lg border border-border bg-surface" />
      </div>
    );
  }

  if (error || !data) {
    return (
      <EmptyState
        icon={<XCircle className="h-8 w-8 text-fail" />}
        title="Backend unavailable"
        description={`Could not load overview metrics from the CodeDNA backend. (${formatErrorForDisplay(error)})`}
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
    );
  }

  const kpis = [
    {
      label: 'Validation Sessions',
      value: data.total_sessions,
      icon: Terminal,
      tone: 'text-engine',
    },
    {
      label: 'Verified Failures Found',
      value: data.verified_failures_discovered,
      icon: XCircle,
      tone: 'text-fail',
    },
    {
      label: 'Tests Executed',
      value: data.total_tests_executed,
      icon: CheckCircle2,
      tone: 'text-pass',
    },
    {
      label: 'Mistake Categories',
      value: data.recurring_mistake_categories,
      icon: Brain,
      tone: 'text-ai',
    },
  ];

  const chartData = data.mistake_distribution.map((item) => ({
    name: formatCategory(item.category),
    count: item.count,
  }));

  return (
    <div className="space-y-6">
      {/* Header action strip */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-ink">
            Don't let AI solve your problem. Let it challenge your solution.
          </h2>
          <p className="mt-1 text-xs text-ink-muted">
            Adversarial test design, isolated validation evidence, and persistent mistake memory.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link
            to="/workspace"
            className="ui-btn inline-flex items-center gap-2 rounded-md border border-engine/50 bg-engine/15 px-3.5 py-2 text-xs font-medium text-engine hover:bg-engine/25"
          >
            <Code2 className="h-3.5 w-3.5" /> Challenge a Solution
          </Link>
          <Link
            to="/problem-setter"
            className="ui-btn inline-flex items-center gap-2 rounded-md border border-border-strong bg-elevated px-3.5 py-2 text-xs font-medium text-ink hover:bg-border"
          >
            <ShieldAlert className="h-3.5 w-3.5" /> Problem Setter Mode
          </Link>
        </div>
      </div>

      {/* KPI strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {kpis.map(({ label, value, icon: Icon, tone }) => (
          <Surface key={label} className="p-4">
            <div className="flex items-center justify-between">
              <span className="text-xs text-ink-muted">{label}</span>
              <Icon className={`h-4 w-4 ${tone}`} />
            </div>
            <div className="tabular-nums mt-2 font-mono text-2xl font-semibold text-ink">
              {value}
            </div>
          </Surface>
        ))}
      </div>

      {/* Main grid */}
      <div className="grid gap-4 lg:grid-cols-5">
        <Surface className="p-4 lg:col-span-3">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-ink">Recurring Mistake Categories</h3>
            <Link to="/mistakes" className="inline-flex items-center gap-1 text-xs text-engine hover:underline">
              Inspect memory <ArrowRight className="h-3 w-3" />
            </Link>
          </div>
          {chartData.length === 0 ? (
            <EmptyState
              icon={<Brain className="h-7 w-7" />}
              title="No verified mistakes recorded yet"
              description="Run a validation session in Programmer Workspace to populate evidence-linked mistake records."
              action={
                <Link
                  to="/workspace"
                  className="ui-btn rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink hover:bg-border"
                >
                  Open Workspace
                </Link>
              }
            />
          ) : (
            <div className="h-56 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData} layout="vertical" margin={{ left: 16, right: 16 }}>
                  <XAxis type="number" stroke="#606D82" fontSize={11} allowDecimals={false} />
                  <YAxis type="category" dataKey="name" stroke="#8E9BB0" fontSize={11} width={140} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: '#151B26',
                      border: '1px solid #303C52',
                      borderRadius: '6px',
                      fontSize: '12px',
                      color: '#E6ECF5',
                    }}
                  />
                  <Bar dataKey="count" fill="#8B5CF6" radius={[0, 4, 4, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </Surface>

        <Surface className="p-4 lg:col-span-2">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-ink">Recent Counterexamples</h3>
            <span className="font-mono text-[10px] uppercase text-ink-subtle">Evidence</span>
          </div>
          {data.recent_counterexamples.length === 0 ? (
            <EmptyState
              icon={<FlaskConical className="h-7 w-7" />}
              title="No counterexamples yet"
              description="Discovered failing inputs will appear here with expected vs actual evidence."
            />
          ) : (
            <div className="space-y-2.5">
              {data.recent_counterexamples.map((ce) => (
                <div
                  key={ce.mistake_id}
                  className="rounded-md border border-border bg-elevated/60 p-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-ink">{formatCategory(ce.category)}</span>
                    <SimulatedBadge isSimulated={ce.is_simulated} />
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-ink-muted">
                    {ce.problem_id} · {ce.verified_behavior}
                  </div>
                  {ce.counterexample_input && (
                    <pre className="mt-2 overflow-x-auto rounded border border-border bg-canvas px-2 py-1.5 font-mono text-[11px] text-fail">
                      {ce.counterexample_input}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          )}
        </Surface>
      </div>

      {/* Recent sessions */}
      <Surface className="p-4">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-ink">Recent Validation Sessions</h3>
          <Link to="/history" className="inline-flex items-center gap-1 text-xs text-engine hover:underline">
            View all <ArrowRight className="h-3 w-3" />
          </Link>
        </div>
        {data.recent_sessions.length === 0 ? (
          <p className="py-6 text-center text-xs text-ink-muted">
            No sessions yet. Start by challenging a solution in the Programmer Workspace.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border text-[11px] uppercase tracking-wider text-ink-subtle">
                <tr>
                  <th className="py-2 pr-4">Session</th>
                  <th className="py-2 pr-4">Problem</th>
                  <th className="py-2 pr-4">Mode</th>
                  <th className="py-2 pr-4">Verdict</th>
                  <th className="py-2 pr-4">Tests</th>
                  <th className="py-2">Source</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.recent_sessions.map((s) => (
                  <tr key={s.session_id} className="hover:bg-elevated/50">
                    <td className="py-2.5 pr-4 font-mono text-[11px] text-engine">{s.session_id}</td>
                    <td className="py-2.5 pr-4 text-ink">{s.problem_title}</td>
                    <td className="py-2.5 pr-4 capitalize text-ink-muted">{s.mode.replace('_', ' ')}</td>
                    <td className="py-2.5 pr-4">
                      <VerdictBadge verdict={s.verdict} />
                    </td>
                    <td className="tabular-nums py-2.5 pr-4 font-mono text-ink-muted">
                      {s.summary_metrics.tests_executed ?? '—'}
                    </td>
                    <td className="py-2.5">
                      {s.is_simulated ? (
                        <SimulatedBadge isSimulated />
                      ) : (
                        <span className="font-mono text-[11px] text-pass">real</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Surface>
    </div>
  );
}
