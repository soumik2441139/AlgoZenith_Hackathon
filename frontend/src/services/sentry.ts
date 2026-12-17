/**
 * Optional Sentry frontend observability with strict privacy scrubbing.
 *
 * - Strictly disabled whenever VITE_SENTRY_DSN is empty.
 * - Session replay is disabled by default (CodeDNA handles potentially private C++ source code).
 * - Never transmits user source code, passwords, cookies, CSRF tokens, or verification tokens.
 * - Failures inside monitoring never affect normal application execution.
 */

const SENSITIVE_KEYS = new Set([
  'source_code',
  'candidate_solution',
  'reference_solution',
  'password',
  'token',
  'verification_token',
  'csrf_token',
  'authorization',
  'cookie',
  'input_data',
  'stdin',
  'stdout',
  'expected_output',
  'actual_output',
]);

export interface FrontendTelemetryConfig {
  dsn: string;
  environment: string;
  release: string;
  tracesSampleRate: number;
  replayEnabled: false;
}

export function getFrontendSentryConfig(): FrontendTelemetryConfig {
  const env = (import.meta as unknown as { env?: Record<string, string | undefined> }).env ?? {};
  const rawRate = Number(env.VITE_SENTRY_TRACES_SAMPLE_RATE ?? '0.05');
  return {
    dsn: (env.VITE_SENTRY_DSN ?? '').trim(),
    environment: (env.VITE_SENTRY_ENVIRONMENT ?? 'development').trim(),
    release: (env.VITE_SENTRY_RELEASE ?? '').trim(),
    tracesSampleRate: Number.isFinite(rawRate) ? Math.max(0, Math.min(1, rawRate)) : 0.05,
    replayEnabled: false,
  };
}

export function scrubTelemetryPayload(input: unknown): unknown {
  if (Array.isArray(input)) {
    return input.map(scrubTelemetryPayload);
  }
  if (input && typeof input === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(input as Record<string, unknown>)) {
      if (SENSITIVE_KEYS.has(k.toLowerCase())) {
        out[k] = '[REDACTED]';
      } else {
        out[k] = scrubTelemetryPayload(v);
      }
    }
    return out;
  }
  return input;
}

let initialized = false;

export function initFrontendSentry(): boolean {
  if (initialized) return true;
  const cfg = getFrontendSentryConfig();
  if (!cfg.dsn) return false;

  // Global unhandled exception & unhandled promise rejection listeners (fail-safe).
  if (typeof window !== 'undefined') {
    window.addEventListener('error', (event) => {
      reportFrontendError(event.error ?? new Error(event.message || 'Unhandled window error'), {
        mechanism: 'window.onerror',
        route: window.location.pathname,
      });
    });
    window.addEventListener('unhandledrejection', (event) => {
      reportFrontendError(
        event.reason instanceof Error ? event.reason : new Error(String(event.reason ?? 'Unhandled rejection')),
        {
          mechanism: 'window.onunhandledrejection',
          route: window.location.pathname,
        }
      );
    });
  }

  initialized = true;
  return true;
}

export function reportFrontendError(error: unknown, context: Record<string, unknown> = {}): void {
  const cfg = getFrontendSentryConfig();
  if (!cfg.dsn) return;
  try {
    const safeContext = scrubTelemetryPayload(context) as Record<string, unknown>;
    const err = error instanceof Error ? error : new Error(String(error));
    // Parsed DSN format: https://<key>@<host>/<project_id>
    const parsed = new URL(cfg.dsn);
    const key = parsed.username;
    const projectId = parsed.pathname.replace(/^\/+/, '');
    if (!key || !projectId) return;

    const envelopeUrl = `${parsed.protocol}//${parsed.host}/api/${projectId}/envelope/?sentry_key=${encodeURIComponent(key)}&sentry_version=7`;
    const eventPayload = {
      event_id: crypto.randomUUID().replace(/-/g, ''),
      level: 'error',
      platform: 'javascript',
      environment: cfg.environment,
      release: cfg.release || undefined,
      tags: {
        service: 'codedna-frontend',
        route: String(safeContext.route ?? (typeof window !== 'undefined' ? window.location.pathname : '/')),
      },
      extra: safeContext,
      exception: {
        values: [
          {
            type: err.name || 'Error',
            value: (err.message || 'Unknown frontend error').slice(0, 500),
          },
        ],
      },
    };
    const envelope = `${JSON.stringify({ event_id: eventPayload.event_id })}\n${JSON.stringify({ type: 'event' })}\n${JSON.stringify(eventPayload)}`;
    if (typeof navigator !== 'undefined' && typeof navigator.sendBeacon === 'function') {
      navigator.sendBeacon(envelopeUrl, new Blob([envelope], { type: 'text/plain;charset=UTF-8' }));
    }
  } catch {
    // Never allow telemetry failures to impact user experience.
  }
}
