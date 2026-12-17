import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Brain, CheckCircle2, RefreshCw, RotateCcw, Search, XCircle } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { EmptyState, formatCategory, SimulatedBadge, Surface } from '../components/Badges';
import { MistakeKnowledgeGraph } from '../components/intelligence/MistakeKnowledgeGraph';

export function MistakeMemoryPage() {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('');
  const [sortBy, setSortBy] = useState<'latest' | 'frequency'>('latest');

  const { data: mistakes = [], isLoading, error, refetch } = useQuery({
    queryKey: ['mistakes'],
    queryFn: api.getMistakes,
  });

  const categories = useMemo(
    () => Array.from(new Set(mistakes.map((m) => m.category))).sort(),
    [mistakes]
  );

  const mostFrequentCategory = useMemo(() => {
    const counts = new Map<string, number>();
    for (const m of mistakes) {
      counts.set(m.category, (counts.get(m.category) || 0) + m.recurrence_count);
    }
    let best = '';
    let bestCount = 0;
    for (const [cat, c] of counts.entries()) {
      if (c > bestCount) {
        best = cat;
        bestCount = c;
      }
    }
    return best ? formatCategory(best) : '—';
  }, [mistakes]);

  const filteredMistakes = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = mistakes.filter((m) => {
      if (categoryFilter && m.category !== categoryFilter) return false;
      if (!q) return true;
      return (
        m.problem_id.toLowerCase().includes(q) ||
        formatCategory(m.category).toLowerCase().includes(q) ||
        (m.verified_behavior || '').toLowerCase().includes(q) ||
        (m.inferred_explanation || '').toLowerCase().includes(q)
      );
    });
    return [...list].sort((a, b) => {
      if (sortBy === 'frequency') return b.recurrence_count - a.recurrence_count;
      return (b.last_observed_at || '').localeCompare(a.last_observed_at || '');
    });
  }, [mistakes, search, categoryFilter, sortBy]);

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

  if (error) {
    return (
      <EmptyState
        icon={<XCircle className="h-8 w-8 text-fail" />}
        title="Could not load Mistake Memory"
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
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-base font-semibold tracking-tight text-ink">
          Evidence-Linked Mistake Memory
        </h2>
        <p className="mt-1 text-xs text-ink-muted">
          CodeDNA remembers the failure patterns behind your previous mistakes so you can avoid repeating them. Only verified (or explicitly simulated) failures are persisted here.
        </p>
      </div>

      {/* Zero-gap Brutalist Telemetry Bento (Stitch 06_mistakes.html) */}
      <div className="grid grid-cols-2 border-2 border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface lg:grid-cols-4">
        <div className="border-b-2 border-r-2 border-light-outline p-4 dark:border-dark-outline lg:border-b-0">
          <div className="text-[11px] font-semibold uppercase text-ink-muted">TOTAL MISTAKES</div>
          <div className="tabular-nums mt-1 font-display text-3xl font-bold text-ink">{mistakes.length}</div>
        </div>
        <div className="border-b-2 border-light-outline p-4 dark:border-dark-outline lg:border-b-0 lg:border-r-2">
          <div className="text-[11px] font-semibold uppercase text-ink-muted">ACTIVE CLUSTERS</div>
          <div className="tabular-nums mt-1 font-display text-3xl font-bold text-signal-orange">{categories.length}</div>
        </div>
        <div className="border-r-2 border-light-outline p-4 dark:border-dark-outline">
          <div className="text-[11px] font-semibold uppercase text-ink-muted">TOP PATTERN</div>
          <div className="mt-2 truncate text-xs font-bold uppercase text-ink">{mostFrequentCategory}</div>
        </div>
        <div className="p-4">
          <div className="text-[11px] font-semibold uppercase text-ink-muted">RESOLVED</div>
          <div className="tabular-nums mt-1 font-display text-3xl font-bold text-pass">
            {mistakes.filter((m) => m.correction_status === 'resolved').length}
          </div>
        </div>
      </div>

      {/* Interactive Knowledge Graph (strictly from actual MistakeRecord data) */}
      <MistakeKnowledgeGraph
        mistakes={mistakes}
        selectedCategory={categoryFilter}
        onSelectCategory={setCategoryFilter}
      />

      {/* Search & filter controls */}
      {mistakes.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-ink-subtle" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search by problem, category, or failure behavior..."
              className="w-full rounded-md border border-border-strong bg-elevated py-1.5 pl-8 pr-3 text-xs text-ink placeholder:text-ink-subtle"
            />
          </div>
          <select
            aria-label="Filter by mistake category"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
            className="rounded-md border border-border-strong bg-elevated px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="">All categories</option>
            {categories.map((c) => (
              <option key={c} value={c}>
                {formatCategory(c)}
              </option>
            ))}
          </select>
          <select
            aria-label="Sort mistakes"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as 'latest' | 'frequency')}
            className="rounded-md border border-border-strong bg-elevated px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="latest">Sort: Latest</option>
            <option value="frequency">Sort: Frequency</option>
          </select>
        </div>
      )}

      {updateMutation.isError && (
        <div className="rounded-md border border-fail/40 bg-fail/10 p-3 text-xs text-fail">
          {formatErrorForDisplay(updateMutation.error)}
        </div>
      )}

      {mistakes.length === 0 ? (
        <EmptyState
          icon={<Brain className="h-8 w-8" />}
          title="No mistake records yet"
          description="Challenge a flawed solution in the Programmer Workspace to start building persistent mistake memory."
        />
      ) : filteredMistakes.length === 0 ? (
        <EmptyState
          icon={<Brain className="h-7 w-7" />}
          title="No matching mistake records"
          description="Try clearing your search or category filter."
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {filteredMistakes.map((m) => (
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

                {m.inferred_explanation && (
                  <p className="mt-1.5 text-xs text-ink-subtle">{m.inferred_explanation}</p>
                )}

                {m.counterexample_input && (
                  <pre className="mt-2 overflow-x-auto rounded border border-border bg-canvas px-2.5 py-2 font-mono text-[11px] text-fail">
                    {m.counterexample_input}
                  </pre>
                )}

                {m.hints && m.hints.length > 0 && (
                  <div className="mt-2 rounded border border-border bg-canvas/60 px-2.5 py-2 text-[11px] text-ink-muted">
                    <div className="font-mono text-[10px] uppercase text-ink-subtle">Saved Learning Hints</div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4">
                      {m.hints.slice(0, 3).map((hint, idx) => (
                        <li key={idx}>{hint}</li>
                      ))}
                    </ul>
                  </div>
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
