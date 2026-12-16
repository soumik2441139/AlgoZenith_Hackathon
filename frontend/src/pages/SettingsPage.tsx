import { useQuery } from '@tanstack/react-query';
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  FlaskConical,
  RefreshCw,
  Server,
  ServerOff,
} from 'lucide-react';
import { api, formatErrorForDisplay, getResolvedApiEndpoint } from '../services/api';
import { Surface } from '../components/Badges';

interface ServiceRow {
  name: string;
  kind: 'backend' | 'ai' | 'validation' | 'database';
  status: string;
  badge: string;
  url: string;
  detail: string;
  notice?: string;
}

function statusBadgeStyle(status: string, isMock: boolean): string {
  if (status === 'ok') {
    return isMock
      ? 'border-warn/40 bg-warn/10 text-warn'
      : 'border-pass/40 bg-pass/10 text-pass';
  }
  if (
    status === 'degraded' ||
    status === 'not_configured' ||
    status === 'paused' ||
    status === 'disabled' ||
    status === 'starting'
  ) {
    return 'border-warn/40 bg-warn/10 text-warn';
  }
  return 'border-fail/40 bg-fail/10 text-fail';
}

export function SettingsPage() {
  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
  });

  const apiEndpoint = getResolvedApiEndpoint();
  const dbEngine = data?.database.engine || 'unknown';
  const isPostgres = dbEngine === 'postgresql';
  const dbLabel = data?.database.label || (isPostgres ? 'PostgreSQL Database' : 'SQLite Database');
  const dbLocation = data?.database.location || (isPostgres ? 'Managed PostgreSQL (TLS)' : 'database/codedna.db');

  const execProvider = data?.validation_engine.execution_provider || data?.config.execution_provider || 'docker';
  const isModal = execProvider === 'modal';

  const aiDetails = data?.ai_service.details || {};
  const aiProviderMode =
    data?.ai_service.provider_mode ||
    (typeof aiDetails.provider_mode === 'string' ? aiDetails.provider_mode : undefined);
  const aiProviderName = typeof aiDetails.provider === 'string' ? aiDetails.provider : undefined;
  const aiModelName = typeof aiDetails.model === 'string' ? aiDetails.model : undefined;
  const aiExternalEnabled =
    data?.ai_service.external_ai_enabled ??
    (typeof aiDetails.external_ai_enabled === 'boolean' ? aiDetails.external_ai_enabled : undefined);
  const aiCredsConfigured =
    data?.ai_service.credentials_configured ??
    (typeof aiDetails.credentials_configured === 'boolean' ? aiDetails.credentials_configured : undefined);
  const aiIsFallback =
    (data?.ai_service.status === 'ok' || data?.ai_service.status === 'disabled') &&
    data.ai_service.mode !== 'mock' &&
    (data.ai_service.status === 'disabled' ||
      aiExternalEnabled === false ||
      data.ai_service.fallback_active === true ||
      aiProviderMode === 'fallback' ||
      aiProviderMode === 'deterministic_only');
  const aiIsExternalLive =
    data?.ai_service.status === 'ok' &&
    data.ai_service.mode !== 'mock' &&
    aiExternalEnabled === true &&
    aiCredsConfigured === true;

  const aiBadge =
    data?.ai_service.status === 'ok'
      ? data.ai_service.mode === 'mock'
        ? 'mock'
        : aiIsExternalLive
        ? `live (${aiModelName || aiProviderName || 'external'})`
        : aiIsFallback
        ? 'deterministic fallback'
        : data.ai_service.mode
      : data?.ai_service.status === 'disabled'
      ? 'deterministic fallback'
      : data?.ai_service.status === 'starting'
      ? 'starting / warming up'
      : data?.ai_service.status === 'degraded'
      ? 'degraded (missing key)'
      : data?.ai_service.status || 'unavailable';

  const valBadge =
    data?.validation_engine.status === 'ok'
      ? data.validation_engine.mode === 'mock'
        ? 'mock'
        : isModal
        ? 'modal · ready'
        : 'docker · ready'
      : data?.validation_engine.status === 'paused'
      ? 'paused (emergency stop)'
      : data?.validation_engine.status === 'starting'
      ? 'starting / warming up'
      : data?.validation_engine.status === 'degraded'
      ? data.validation_engine.emergency_stop
        ? 'paused (emergency stop)'
        : 'degraded'
      : data?.validation_engine.status === 'not_configured'
      ? 'not configured'
      : 'unavailable';

  const rows: ServiceRow[] = [
    {
      name: 'Main Application Backend',
      kind: 'backend',
      status: data ? data.backend.status : error ? 'unavailable' : 'checking',
      badge: data
        ? `${data.backend.mode}${data.backend.environment ? ` · ${data.backend.environment}` : ''}`
        : error
        ? 'offline'
        : 'checking',
      url: apiEndpoint,
      detail: `Orchestrates workflows, auth, async dispatch${data?.backend.qstash_enabled ? ' (QStash)' : ''}, and ${
        isPostgres ? 'PostgreSQL' : 'SQLite'
      } persistence.`,
      notice: error ? formatErrorForDisplay(error) : undefined,
    },
    {
      name: 'AI Intelligence Service',
      kind: 'ai',
      status: aiIsFallback ? 'disabled' : data?.ai_service.status || 'unavailable',
      badge: aiBadge,
      url: data?.ai_service.configured_url || 'Not reported',
      detail: aiIsExternalLive
        ? `Service healthy · External LLM enabled (${aiProviderName || 'provider'} / ${aiModelName || 'model'}) · Credentials configured.`
        : aiIsFallback
        ? `Service healthy · External LLM intentionally disabled (deterministic fallback active${
            aiCredsConfigured ? '; provider key configured' : ''
          }).`
        : data?.ai_service.status === 'starting'
        ? 'Container is warming up from scale-to-zero; refresh shortly.'
        : data?.ai_service.mode === 'mock'
        ? 'Simulated mock AI adapter active (USE_MOCK_AI=true).'
        : 'Assumption analysis, test strategy hints, and evidence-grounded explanations.',
      notice: data?.ai_service.error,
    },
    {
      name: isModal ? 'Modal C++17 Execution Provider' : 'Adversarial Validation Engine',
      kind: 'validation',
      status: data?.validation_engine.status || 'unavailable',
      badge: valBadge,
      url:
        data?.validation_engine.configured_url ||
        (isModal ? 'modal://on-demand-consumer' : 'Not configured'),
      detail: isModal
        ? `On-demand isolated C++17 gVisor sandboxes via ${
            data?.validation_engine.consumer_job || 'ACA consumer job'
          }${data?.validation_engine.dispatch_mode ? ` (${data.validation_engine.dispatch_mode} dispatch)` : ''}.`
        : 'Isolated C++17 Docker execution, differential testing, shrinking, and mutation testing.',
      notice: data?.validation_engine.error,
    },
    {
      name: dbLabel,
      kind: 'database',
      status: data?.database.status || 'unavailable',
      badge: data?.database.status === 'ok' ? dbEngine : data?.database.status || 'offline',
      url: dbLocation,
      detail: 'Stores accounts, sessions, validation reports, spend ledgers, and deduplicated mistake memory.',
      notice: data?.database.error,
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">Service Connectivity & Runtime Status</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Live status reported directly by the active backend, database health probe, AI service, and execution provider.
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
          const isOk = r.status === 'ok';
          const isWarn =
            r.status === 'degraded' ||
            r.status === 'not_configured' ||
            r.status === 'paused' ||
            r.status === 'disabled' ||
            r.status === 'starting';
          const isMock = r.badge === 'mock';
          return (
            <Surface key={r.kind} className="p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-2">
                  {r.kind === 'database' ? (
                    <Database className={`h-4 w-4 ${isOk ? 'text-engine' : 'text-fail'}`} />
                  ) : isOk ? (
                    <Server className="h-4 w-4 text-pass" />
                  ) : isWarn ? (
                    <AlertTriangle className="h-4 w-4 text-warn" />
                  ) : (
                    <ServerOff className="h-4 w-4 text-fail" />
                  )}
                  <h3 className="text-sm font-semibold text-ink">{r.name}</h3>
                </div>
                <span
                  className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${statusBadgeStyle(
                    r.status,
                    isMock
                  )}`}
                >
                  {isMock ? (
                    <FlaskConical className="h-3 w-3" />
                  ) : isWarn ? (
                    <AlertTriangle className="h-3 w-3" />
                  ) : (
                    <CheckCircle2 className="h-3 w-3" />
                  )}
                  {r.badge}
                </span>
              </div>
              <p className="mt-2 text-xs text-ink-muted">{r.detail}</p>
              {r.notice && (
                <p className={`mt-2 text-xs ${isWarn ? 'text-warn' : 'text-fail'}`}>{r.notice}</p>
              )}
              <div className="mt-3 break-all rounded border border-border bg-canvas px-2.5 py-1.5 font-mono text-[11px] text-ink-subtle">
                {r.url}
              </div>
            </Surface>
          );
        })}
      </div>

      <Surface className="p-4 text-xs text-ink-muted">
        <h3 className="text-sm font-semibold text-ink">Honest Execution & Simulation Policy</h3>
        <p className="mt-1.5 leading-relaxed">
          When <code className="font-mono text-ink">USE_MOCK_AI=true</code> or{' '}
          <code className="font-mono text-ink">USE_MOCK_VALIDATION=true</code>, CodeDNA uses contract-compliant
          mock adapters for independent local development. All simulated results are explicitly labeled with a{' '}
          <span className="text-warn">Simulated Mock Data</span> badge and are never presented as real C++17 sandbox execution.
          If real validation mode is enabled and the execution provider is unavailable or paused, CodeDNA fails closed with a structured error.
        </p>
      </Surface>
    </div>
  );
}
