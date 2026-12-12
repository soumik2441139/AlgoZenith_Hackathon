import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Database, FlaskConical, RefreshCw, Server, ServerOff } from 'lucide-react';
import { api } from '../services/api';
import { Surface } from '../components/Badges';

export function SettingsPage() {
  const { data, isFetching, refetch } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
  });

  const rows = [
    {
      name: 'Main Application Backend',
      status: data?.backend.status,
      mode: data?.backend.mode || 'live',
      url: 'http://localhost:8000',
      detail: 'Orchestrates workflows, adapters, and SQLite persistence.',
    },
    {
      name: 'AI Intelligence Service (Soumik)',
      status: data?.ai_service.status,
      mode: data?.ai_service.mode,
      url: data?.ai_service.configured_url || 'http://localhost:8001',
      detail: 'Assumption analysis, test strategy hints, and explanations.',
    },
    {
      name: 'Adversarial Validation Engine (Raunak)',
      status: data?.validation_engine.status,
      mode: data?.validation_engine.mode,
      url: data?.validation_engine.configured_url || 'http://localhost:8002',
      detail: 'Isolated C++17 execution, differential testing, shrinking, mutation testing.',
    },
    {
      name: 'Local SQLite Database',
      status: data?.database.status,
      mode: data?.database.engine || 'sqlite',
      url: 'database/codedna.db',
      detail: 'Stores submissions, validation reports, and deduplicated mistake memory.',
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">Service Connectivity & Local Configuration</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Switch between mock and real services via environment variables (`USE_MOCK_AI`, `USE_MOCK_VALIDATION`) in `.env`.
          </p>
        </div>
        <button
          type="button"
          onClick={() => refetch()}
          className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-elevated px-3 py-1.5 text-xs text-ink hover:bg-border"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? 'animate-spin' : ''}`} />
          Refresh Status
        </button>
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        {rows.map((r) => {
          const ok = r.status === 'ok';
          return (
            <Surface key={r.name} className="p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-2">
                  {r.name.includes('SQLite') ? (
                    <Database className="h-4 w-4 text-engine" />
                  ) : ok ? (
                    <Server className="h-4 w-4 text-pass" />
                  ) : (
                    <ServerOff className="h-4 w-4 text-fail" />
                  )}
                  <h3 className="text-sm font-semibold text-ink">{r.name}</h3>
                </div>
                <span
                  className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                    !ok
                      ? 'border-fail/40 bg-fail/10 text-fail'
                      : r.mode === 'mock'
                      ? 'border-warn/40 bg-warn/10 text-warn'
                      : 'border-pass/40 bg-pass/10 text-pass'
                  }`}
                >
                  {r.mode === 'mock' ? <FlaskConical className="h-3 w-3" /> : <CheckCircle2 className="h-3 w-3" />}
                  {!ok ? 'offline' : r.mode}
                </span>
              </div>
              <p className="mt-2 text-xs text-ink-muted">{r.detail}</p>
              <div className="mt-3 rounded border border-border bg-canvas px-2.5 py-1.5 font-mono text-[11px] text-ink-subtle">
                {r.url}
              </div>
            </Surface>
          );
        })}
      </div>

      <Surface className="p-4 text-xs text-ink-muted">
        <h3 className="text-sm font-semibold text-ink">Honest Simulation Policy</h3>
        <p className="mt-1.5 leading-relaxed">
          When <code className="font-mono text-ink">USE_MOCK_AI=true</code> or{' '}
          <code className="font-mono text-ink">USE_MOCK_VALIDATION=true</code>, CodeDNA uses contract-compliant
          mock adapters for independent local development. All simulated results are explicitly labeled with a{' '}
          <span className="text-warn">Simulated Mock Data</span> badge and are never presented as real C++17 sandbox execution.
          If real validation mode is enabled and the engine is unreachable, CodeDNA fails closed with{' '}
          <code className="font-mono text-fail">infrastructure_failure</code>.
        </p>
      </Surface>
    </div>
  );
}
