import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { History } from 'lucide-react';
import { api } from '../services/api';
import { EmptyState, SimulatedBadge, Surface, VerdictBadge } from '../components/Badges';

export function HistoryPage() {
  const [modeFilter, setModeFilter] = useState<string>('');
  const { data: sessions = [], isLoading } = useQuery({
    queryKey: ['history', modeFilter],
    queryFn: () => api.getHistory(modeFilter || undefined),
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">Validation History</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Audit trail of all Programmer Mode and Problem Setter Mode sessions persisted in SQLite.
          </p>
        </div>
        <select
          value={modeFilter}
          onChange={(e) => setModeFilter(e.target.value)}
          className="rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink"
        >
          <option value="">All modes</option>
          <option value="programmer">Programmer Mode</option>
          <option value="problem_setter">Problem Setter Mode</option>
        </select>
      </div>

      {isLoading ? (
        <div className="h-64 animate-pulse rounded-lg border border-border bg-surface" />
      ) : sessions.length === 0 ? (
        <EmptyState
          icon={<History className="h-8 w-8" />}
          title="No validation sessions found"
          description="Run a validation or mutation evaluation to record sessions here."
        />
      ) : (
        <Surface className="overflow-x-auto p-4">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-border text-[11px] uppercase tracking-wider text-ink-subtle">
              <tr>
                <th className="py-2 pr-4">Session ID</th>
                <th className="py-2 pr-4">Problem</th>
                <th className="py-2 pr-4">Mode</th>
                <th className="py-2 pr-4">Status</th>
                <th className="py-2 pr-4">Verdict</th>
                <th className="py-2 pr-4">Tests</th>
                <th className="py-2">Data Source</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {sessions.map((s) => (
                <tr key={s.session_id} className="hover:bg-elevated/50">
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
                  <td className="py-2.5">
                    {s.is_simulated ? (
                      <SimulatedBadge isSimulated />
                    ) : (
                      <span className="font-mono text-[11px] text-pass">{s.data_source}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Surface>
      )}
    </div>
  );
}
