import { Link } from 'react-router-dom';
import type { ValidationSession } from '../../types/contracts';
import { Surface } from '../Badges';

interface ActivityLogMatrixProps {
  sessions: ValidationSession[];
}

/**
 * Linear-inspired Activity Log pill matrix rendered strictly from actual
 * ValidationSession records (zero fabricated sessions or metrics).
 */
export function ActivityLogMatrix({ sessions }: ActivityLogMatrixProps) {
  if (sessions.length === 0) return null;

  const recent = sessions.slice(0, 7);

  const rows = [
    {
      key: 'fail',
      label: 'Verified Failures',
      color: 'bg-fail',
      match: (s: ValidationSession) => s.verdict === 'verified_failure_found',
    },
    {
      key: 'pass',
      label: 'Passed Runs',
      color: 'bg-pass',
      match: (s: ValidationSession) => s.verdict === 'no_failure_found',
    },
    {
      key: 'warn',
      label: 'Inconclusive / Partial',
      color: 'bg-warn',
      match: (s: ValidationSession) =>
        s.verdict === 'inconclusive' ||
        s.verdict === 'partially_completed' ||
        s.workflow_status === 'partially_completed',
    },
    {
      key: 'setter',
      label: 'Problem Setter',
      color: 'bg-ai',
      match: (s: ValidationSession) => s.mode === 'problem_setter',
    },
  ];

  return (
    <Surface className="p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold text-ink">Validation Activity Log</h3>
          <span className="font-mono text-[10px] text-ink-subtle">
            Last {recent.length} session{recent.length === 1 ? '' : 's'}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[10px] text-ink-muted">
          <span className="inline-flex items-center gap-1.5"><span className="h-1.5 w-3 rounded-full bg-fail" /> Failure</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-1.5 w-3 rounded-full bg-pass" /> Passed</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-1.5 w-3 rounded-full bg-warn" /> Partial</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-1.5 w-3 rounded-full bg-ai" /> Setter</span>
        </div>
      </div>

      <div className="overflow-x-auto rounded-lg border border-border-subtle bg-canvas">
        <table className="w-full min-w-[540px] border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-border-subtle font-mono text-[10px] text-ink-subtle">
              <th className="w-44 border-r border-border-subtle px-3 py-2 font-medium">Category</th>
              {recent.map((s) => (
                <th key={s.session_id} className="border-r border-border-subtle px-2.5 py-2 font-normal last:border-r-0">
                  <Link
                    to={`/history?session=${encodeURIComponent(s.session_id)}`}
                    className="block truncate text-ink hover:text-engine"
                    title={`${s.problem_title} (${s.session_id})`}
                  >
                    {s.session_id.slice(0, 10)}
                  </Link>
                  <div className="truncate text-[9px] text-ink-subtle">{s.problem_title}</div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-subtle">
            {rows.map((row) => {
              const count = recent.filter(row.match).length;
              return (
                <tr key={row.key}>
                  <td className="border-r border-border-subtle px-3 py-2.5 text-[11px] text-ink-muted">
                    <div className="flex items-center justify-between gap-2">
                      <span>{row.label}</span>
                      <span className="tabular-nums rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink">
                        {count}
                      </span>
                    </div>
                  </td>
                  {recent.map((s) => {
                    const active = row.match(s);
                    return (
                      <td
                        key={`${row.key}-${s.session_id}`}
                        className="border-r border-border-subtle px-2.5 py-2.5 last:border-r-0"
                      >
                        {active ? (
                          <Link
                            to={`/history?session=${encodeURIComponent(s.session_id)}`}
                            title={`${s.problem_title} · ${s.verdict || s.workflow_status}`}
                            className={`block h-2 w-10 rounded-full ${row.color} opacity-90 transition-opacity hover:opacity-100`}
                          />
                        ) : (
                          <span className="block h-1.5 w-6 rounded-full bg-border-subtle/50" />
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Surface>
  );
}
