import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Brain, CheckCircle2, RotateCcw } from 'lucide-react';
import { api } from '../services/api';
import { EmptyState, formatCategory, SimulatedBadge, Surface } from '../components/Badges';

export function MistakeMemoryPage() {
  const queryClient = useQueryClient();
  const { data: mistakes = [], isLoading } = useQuery({
    queryKey: ['mistakes'],
    queryFn: api.getMistakes,
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) =>
      api.updateMistake(id, { correction_status: status }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['mistakes'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard-summary'] });
    },
  });

  if (isLoading) {
    return <div className="h-64 animate-pulse rounded-lg border border-border bg-surface" />;
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold text-ink">Evidence-Linked Mistake Memory</h2>
        <p className="mt-1 text-xs text-ink-muted">
          Deduplicated failure fingerprints observed across validation runs. Only verified (or explicitly simulated) failures are persisted here.
        </p>
      </div>

      {mistakes.length === 0 ? (
        <EmptyState
          icon={<Brain className="h-8 w-8" />}
          title="No mistake records yet"
          description="Challenge a flawed solution in the Programmer Workspace to start building persistent mistake memory."
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {mistakes.map((m) => (
            <Surface key={m.mistake_id} className="flex flex-col justify-between p-4">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-ink">{formatCategory(m.category)}</span>
                    <SimulatedBadge isSimulated={m.is_simulated} />
                  </div>
                  <span
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                      m.correction_status === 'resolved'
                        ? 'border-pass/40 bg-pass/10 text-pass'
                        : m.correction_status === 'reoccurred'
                        ? 'border-warn/40 bg-warn/10 text-warn'
                        : 'border-fail/40 bg-fail/10 text-fail'
                    }`}
                  >
                    {m.correction_status}
                  </span>
                </div>

                <div className="mt-2 font-mono text-[11px] text-ink-subtle">
                  fp: {m.fingerprint.slice(0, 12)} · recurrences:{' '}
                  <strong className="tabular-nums text-ink">{m.recurrence_count}</strong> · problem:{' '}
                  <span className="text-engine">{m.problem_id}</span>
                </div>

                {m.verified_behavior && (
                  <p className="mt-2 text-xs text-ink-muted">{m.verified_behavior}</p>
                )}

                {m.counterexample_input && (
                  <pre className="mt-2 overflow-x-auto rounded border border-border bg-canvas px-2.5 py-2 font-mono text-[11px] text-fail">
                    {m.counterexample_input}
                  </pre>
                )}
              </div>

              <div className="mt-4 flex items-center justify-between border-t border-border pt-3 text-[11px]">
                <span className="text-ink-subtle">
                  Classification: <strong className="text-ink-muted">{m.classification_status}</strong>
                </span>
                {m.correction_status !== 'resolved' ? (
                  <button
                    type="button"
                    onClick={() => updateMutation.mutate({ id: m.mistake_id, status: 'resolved' })}
                    className="ui-btn inline-flex items-center gap-1 rounded border border-pass/40 bg-pass/10 px-2.5 py-1 font-medium text-pass hover:bg-pass/20"
                  >
                    <CheckCircle2 className="h-3 w-3" /> Mark Resolved
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => updateMutation.mutate({ id: m.mistake_id, status: 'unresolved' })}
                    className="ui-btn inline-flex items-center gap-1 rounded border border-border-strong bg-elevated px-2.5 py-1 font-medium text-ink-muted hover:text-ink"
                  >
                    <RotateCcw className="h-3 w-3" /> Reopen
                  </button>
                )}
              </div>
            </Surface>
          ))}
        </div>
      )}
    </div>
  );
}
