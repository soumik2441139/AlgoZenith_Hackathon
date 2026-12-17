import { useState } from 'react';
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
import { IntegrationsPanel } from '../components/integrations/IntegrationsPanel';
import { AsciiWaterCanvas } from '../components/branding/AsciiWaterCanvas';

interface ServiceRow {
  name: string;
  kind: 'backend' | 'ai' | 'validation' | 'database' | 'email';
  status: string;
  badge: string;
  url: string;
  detail: string;
  notice?: string;
}

function statusBadgeStyle(status: string, isMock: boolean): string {
  if (status === 'ok' || status === 'configured') {
    return isMock
      ? 'border-warn bg-warn/15 text-warn'
      : 'border-pass bg-pass/15 text-pass';
  }
  if (
    status === 'degraded' ||
    status === 'not_configured' ||
    status === 'paused' ||
    status === 'disabled' ||
    status === 'starting'
  ) {
    return 'border-warn bg-warn/15 text-warn';
  }
  return 'border-fail bg-fail/15 text-fail';
}

export function SettingsPage() {
  const [rippleEnabled, setRippleEnabled] = useState<boolean>(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return true;
    return !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  });

  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
  });

  const apiEndpoint = getResolvedApiEndpoint();
  const dbEngine = data?.database.engine || 'unknown';
  const isPostgres = dbEngine === 'postgresql';
  const dbLabel = data?.database.label || (isPostgres ? 'PostgreSQL Database' : 'SQLite Database');
  const dbLocation =
    data?.database.location || (isPostgres ? 'Managed PostgreSQL (TLS)' : 'database/codedna.db');

  const execProvider =
    data?.validation_engine.execution_provider || data?.config.execution_provider || 'docker';
  const isModal = execProvider === 'modal';
  const isDaytona = execProvider === 'daytona';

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
    (typeof aiDetails.credentials_configured === 'boolean'
      ? aiDetails.credentials_configured
      : undefined);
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
        : isDaytona
        ? 'daytona · ready'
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
      name: isDaytona
        ? 'Daytona C++17 Execution Provider'
        : isModal
        ? 'Modal C++17 Execution Provider'
        : 'Adversarial Validation Engine',
      kind: 'validation',
      status: data?.validation_engine.status || 'unavailable',
      badge: valBadge,
      url:
        data?.validation_engine.configured_url ||
        (isDaytona
          ? 'daytona://on-demand-consumer'
          : isModal
          ? 'modal://on-demand-consumer'
          : 'Not configured'),
      detail: isDaytona
        ? `On-demand isolated C++17 Daytona sandboxes (network_block_all=true) via ${
            data?.validation_engine.consumer_job || 'ACA consumer job'
          }${data?.validation_engine.dispatch_mode ? ` (${data.validation_engine.dispatch_mode} dispatch)` : ''}.`
        : isModal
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
    {
      name: 'Email Delivery Provider (Resend)',
      kind: 'email',
      status: data?.email_delivery?.status || 'not_configured',
      badge:
        data?.email_delivery?.status === 'configured'
          ? 'CONFIGURED'
          : data?.email_delivery?.status === 'degraded'
          ? 'DEGRADED'
          : data?.email_delivery?.status === 'unavailable'
          ? 'UNAVAILABLE'
          : 'NOT CONFIGURED',
      url: data?.email_delivery?.configured ? 'resend://transactional-outbox' : 'Not configured',
      detail: data?.email_delivery?.verification_required
        ? 'Transactional email verification required for new accounts (independent PostgreSQL outbox).'
        : 'Optional transactional email verification (EMAIL_VERIFICATION_REQUIRED=false).',
    },
  ];

  return (
    <div className="relative">
      {/* Interactive Stitch ASCII Water Ripple Canvas */}
      <AsciiWaterCanvas enabled={rippleEnabled} />

      <div className="relative z-10 space-y-6 pb-24">
        {/* Top Action Strip */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-2 border-light-outline bg-light-surface/80 p-4 backdrop-blur-[1px] dark:border-dark-outline dark:bg-dark-surface/80">
          <div>
            <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider">
              <span className="animate-blink inline-block h-2 w-2 bg-signal-orange" />
              <span>// SETTINGS // SYSTEM STATUS</span>
            </div>
            <p className="mt-1 text-xs text-ink-muted">
              Click or move across the canvas to trigger ASCII wave ripples. Live telemetry reported directly by active services.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setRippleEnabled((v) => !v)}
              className="ui-btn flex items-center gap-1.5 border-2 border-light-outline bg-light-surface px-3 py-1.5 text-xs font-semibold uppercase hover:border-signal-orange dark:border-dark-outline dark:bg-dark-surface"
            >
              <span
                className={`inline-block h-2 w-2 ${
                  rippleEnabled ? 'bg-signal-orange' : 'bg-border'
                }`}
              />
              <span>{rippleEnabled ? 'RIPPLE: ON' : 'RIPPLE: PAUSED'}</span>
            </button>
            <button
              type="button"
              onClick={() => refetch()}
              className="ui-btn inline-flex items-center gap-1.5 border-2 border-light-outline bg-light-surface-container-low px-3 py-1.5 text-xs font-semibold uppercase hover:border-signal-orange dark:border-dark-outline dark:bg-dark-surface-container"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? 'animate-spin text-signal-orange' : ''}`} />
              <span>REFRESH STATUS</span>
            </button>
          </div>
        </div>

        {/* Exact Stitch 4-Column Zero-Gap Service Status Bento */}
        <section className="grid grid-cols-1 border-2 border-light-outline bg-light-surface/80 backdrop-blur-[1px] dark:border-dark-outline dark:bg-dark-surface/80 md:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-1 border-b-2 border-light-outline p-4 transition-colors hover:bg-elevated dark:border-dark-outline md:border-r-2 lg:border-b-0">
            <div className="text-[11px] font-semibold uppercase text-ink-muted">MAIN BACKEND</div>
            <div
              className={`font-mono text-lg font-bold uppercase ${
                data?.backend.status === 'ok' ? 'text-pass' : 'text-fail'
              }`}
            >
              {data ? (data.backend.status === 'ok' ? 'HEALTHY' : data.backend.status) : 'OFFLINE'}
            </div>
          </div>

          <div className="space-y-1 border-b-2 border-light-outline p-4 transition-colors hover:bg-elevated dark:border-dark-outline lg:border-b-0 lg:border-r-2">
            <div className="text-[11px] font-semibold uppercase text-ink-muted">ADVERSARIAL AI</div>
            <div
              className={`font-mono text-lg font-bold uppercase ${
                aiIsExternalLive
                  ? 'text-signal-orange'
                  : aiIsFallback
                  ? 'text-warn'
                  : 'text-fail'
              }`}
            >
              {aiIsExternalLive ? 'ACTIVE' : aiIsFallback ? 'FALLBACK' : (data?.ai_service.status || 'OFFLINE')}
            </div>
          </div>

          <div className="space-y-1 border-b-2 border-light-outline p-4 transition-colors hover:bg-elevated dark:border-dark-outline md:border-b-0 md:border-r-2">
            <div className="text-[11px] font-semibold uppercase text-ink-muted">
              C++17 SANDBOX ({execProvider.toUpperCase()})
            </div>
            <div
              className={`font-mono text-lg font-bold uppercase ${
                data?.validation_engine.status === 'ok'
                  ? 'text-pass'
                  : data?.validation_engine.status === 'paused'
                  ? 'text-warn'
                  : 'text-fail'
              }`}
            >
              {data?.validation_engine.status === 'ok'
                ? 'READY'
                : data?.validation_engine.status || 'OFFLINE'}
            </div>
          </div>

          <div className="space-y-1 p-4 transition-colors hover:bg-elevated">
            <div className="text-[11px] font-semibold uppercase text-ink-muted">
              {isPostgres ? 'POSTGRES DNA GRAPH' : 'SQLITE DNA GRAPH'}
            </div>
            <div
              className={`font-mono text-lg font-bold uppercase ${
                data?.database.status === 'ok' ? 'text-pass' : 'text-fail'
              }`}
            >
              {data?.database.status === 'ok' ? 'CONNECTED' : data?.database.status || 'OFFLINE'}
            </div>
          </div>
        </section>

        {/* Detailed Service Telemetry Cards */}
        <div className="grid gap-4 md:grid-cols-2">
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
              <Surface
                key={r.kind}
                className="bg-light-surface/80 p-4 backdrop-blur-[1px] transition-transform duration-150 hover:-translate-y-0.5 dark:bg-dark-surface/80"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-2">
                    {r.kind === 'database' ? (
                      <Database className={`h-4 w-4 ${isOk ? 'text-signal-orange' : 'text-fail'}`} />
                    ) : isOk ? (
                      <Server className="h-4 w-4 text-pass" />
                    ) : isWarn ? (
                      <AlertTriangle className="h-4 w-4 text-warn" />
                    ) : (
                      <ServerOff className="h-4 w-4 text-fail" />
                    )}
                    <h3 className="text-xs font-bold uppercase text-ink">{r.name}</h3>
                  </div>
                  <span
                    className={`inline-flex items-center gap-1 border-2 px-2 py-0.5 font-mono text-[10px] font-semibold uppercase ${statusBadgeStyle(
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
                <div className="mt-3 break-all border border-border bg-canvas px-2.5 py-1.5 font-mono text-[11px] text-ink-subtle">
                  {r.url}
                </div>
              </Surface>
            );
          })}
        </div>

        {/* Honest Execution & Simulation Policy */}
        <Surface className="bg-light-surface/80 p-4 backdrop-blur-[1px] dark:bg-dark-surface/80">
          <h3 className="text-xs font-bold uppercase tracking-wider text-ink">
            Honest Execution &amp; Simulation Policy
          </h3>
          <p className="mt-1.5 text-xs text-ink-muted">
            CodeDNA never fabricates C++17 execution verdicts or silently replaces real isolated sandbox runs with mock data. Reference and infrastructure errors are classified separately from verified candidate failures.
          </p>
        </Surface>

        {/* External Ecosystem Integrations & Problem Import */}
        <IntegrationsPanel />
      </div>
    </div>
  );
}
