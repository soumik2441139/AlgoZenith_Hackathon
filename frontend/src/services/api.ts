import type {
  AsyncJobStatus,
  AuthUser,
  DashboardSummary,
  GitHubConnectionResponse,
  ImportedProblemRecord,
  IntegrationsStatusResponse,
  MistakeRecord,
  MutantInput,
  ProblemSpec,
  ServicesStatus,
  ValidationSession,
} from '../types/contracts';

export const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
export const ASYNC_JOBS_ENABLED = import.meta.env.VITE_ASYNC_JOBS === 'true';

export function getResolvedApiEndpoint(): string {
  if (API_BASE.startsWith('/')) {
    if (typeof window !== 'undefined' && window.location?.origin) {
      return `${window.location.origin}${API_BASE}`;
    }
    return API_BASE;
  }
  return API_BASE;
}

export type ApiErrorKind = 'validation' | 'timeout' | 'infrastructure' | 'auth' | 'rate_limit' | 'unknown';

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly kind: ApiErrorKind;

  constructor(message: string, opts: { status: number; code: string; kind: ApiErrorKind }) {
    super(message);
    this.name = 'ApiError';
    this.status = opts.status;
    this.code = opts.code;
    this.kind = opts.kind;
  }
}

function classifyErrorKind(status: number, code: string): ApiErrorKind {
  const upper = code.toUpperCase();
  if (status === 408 || status === 504 || upper.includes('TIMEOUT')) return 'timeout';
  if (status === 401 || status === 403 || upper.includes('AUTH') || upper.includes('CREDENTIAL')) return 'auth';
  if (status === 429 || upper.includes('RATE_LIMIT') || upper.includes('CAPACITY')) return 'rate_limit';
  if (status === 400 || status === 413 || status === 422 || upper.includes('VALIDATION') || upper.includes('INVALID')) {
    return 'validation';
  }
  if (
    status >= 500 ||
    status === 0 ||
    upper.includes('UNAVAILABLE') ||
    upper.includes('INFRASTRUCTURE') ||
    upper.includes('BUDGET') ||
    upper.includes('EMERGENCY')
  ) {
    return 'infrastructure';
  }
  return 'unknown';
}

function stringifyUnknownDetail(detail: unknown): { code?: string; message: string } {
  if (typeof detail === 'string' && detail.trim()) {
    return { message: detail.trim() };
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const parts = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const rec = item as Record<string, unknown>;
          const loc = Array.isArray(rec.loc)
            ? rec.loc.filter((seg) => seg !== 'body').join('.')
            : '';
          const msg = typeof rec.msg === 'string' ? rec.msg : typeof rec.message === 'string' ? rec.message : '';
          if (loc && msg) return `${loc}: ${msg}`;
          if (msg) return msg;
          return JSON.stringify(rec);
        }
        return String(item);
      })
      .filter(Boolean);
    return { code: 'VALIDATION_ERROR', message: parts.join('; ') };
  }
  if (detail && typeof detail === 'object') {
    const rec = detail as Record<string, unknown>;
    const code = typeof rec.code === 'string' && rec.code.trim() ? rec.code.trim() : undefined;
    if (typeof rec.message === 'string' && rec.message.trim()) {
      return { code, message: rec.message.trim() };
    }
    if (typeof rec.error === 'string' && rec.error.trim()) {
      return { code, message: rec.error.trim() };
    }
    if (typeof rec.detail === 'string' && rec.detail.trim()) {
      return { code, message: rec.detail.trim() };
    }
    try {
      const serialized = JSON.stringify(rec);
      if (serialized && serialized !== '{}') {
        return { code, message: serialized };
      }
    } catch {
      // ignore circular JSON
    }
  }
  return { message: '' };
}

export function buildApiError(status: number, errBody: unknown): ApiError {
  const rec = errBody && typeof errBody === 'object' ? (errBody as Record<string, unknown>) : null;
  const candidate = rec && 'detail' in rec ? rec.detail : errBody;
  const parsed = stringifyUnknownDetail(candidate);
  const code = parsed.code || (status === 422 ? 'VALIDATION_ERROR' : status >= 500 ? 'INFRASTRUCTURE_ERROR' : `HTTP_${status}`);
  const message = parsed.message || `Request failed (HTTP ${status}).`;
  const kind = classifyErrorKind(status, code);
  return new ApiError(message, { status, code, kind });
}

export function formatErrorForDisplay(err: unknown): string {
  if (err instanceof ApiError) {
    return `${err.code}: ${err.message}`;
  }
  if (err instanceof Error) {
    const msg = err.message && err.message !== '[object Object]' ? err.message : 'Unexpected application error.';
    if (err.name === 'AbortError' || msg.toLowerCase().includes('timeout')) {
      return `REQUEST_TIMEOUT: ${msg}`;
    }
    if (msg === 'Failed to fetch') {
      return 'NETWORK_ERROR: Could not reach the CodeDNA backend API. Check service status and try again.';
    }
    return msg;
  }
  const parsed = stringifyUnknownDetail(err);
  if (parsed.message) {
    return parsed.code ? `${parsed.code}: ${parsed.message}` : parsed.message;
  }
  return 'Unexpected error while communicating with the server.';
}

export function mergeRequestHeaders(initHeaders?: HeadersInit): Headers {
  const headers = new Headers(initHeaders);
  if (!headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  return headers;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers: initHeaders, ...restInit } = init || {};
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      credentials: 'include',
      ...restInit,
      headers: mergeRequestHeaders(initHeaders),
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new ApiError('The request timed out before the server responded.', {
        status: 408,
        code: 'REQUEST_TIMEOUT',
        kind: 'timeout',
      });
    }
    throw new ApiError('Could not reach the CodeDNA backend API. Check network or service status.', {
      status: 0,
      code: 'BACKEND_UNREACHABLE',
      kind: 'infrastructure',
    });
  }
  if (!res.ok) {
    if (typeof window !== 'undefined' && (res.status === 401 || res.status === 403) && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event('codedna:auth-invalid'));
    }
    let errBody: unknown = null;
    try {
      errBody = await res.json();
    } catch {
      try {
        const text = (await res.text()).trim();
        if (text) errBody = text.slice(0, 300);
      } catch {
        // keep default message
      }
    }
    throw buildApiError(res.status, errBody);
  }
  return res.json() as Promise<T>;
}

export interface AuthRegisterResponse extends AuthUser {
  verification_required?: boolean;
  verification_method?: 'email_otp' | 'email_link';
  email_verified?: boolean;
  challenge_id?: string;
  email_masked?: string;
  expires_in?: number;
  resend_available_in?: number;
  email_delivery_status?: string;
  message?: string;
}

export const api = {
  authMe: () => request<AuthUser>('/auth/me'),
  authRegister: (payload: { email: string; display_name: string; password: string }) =>
    request<AuthRegisterResponse>('/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
  authVerifyOtp: (payload: { challenge_id: string; otp: string }) =>
    request<AuthUser & { verified: boolean; message: string }>('/auth/verify-otp', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  authVerifyEmailLink: (token: string) =>
    request<{ verified: boolean; email: string; message: string }>('/auth/verify-email', {
      method: 'POST',
      body: JSON.stringify({ token }),
    }),
  authResendOtp: (payload: { challenge_id: string }) =>
    request<{
      accepted: boolean;
      challenge_id: string;
      email_masked?: string;
      expires_in: number;
      resend_available_in: number;
      email_delivery_status?: string;
      message: string;
    }>('/auth/resend-otp', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  authForgotPassword: (payload: { email: string }) =>
    request<{
      accepted: boolean;
      challenge_id: string;
      expires_in: number;
      resend_available_in: number;
      message: string;
    }>('/auth/forgot-password', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  authVerifyResetOtp: (payload: { challenge_id: string; otp: string }) =>
    request<{ verified: boolean; reset_token: string; expires_in: number; message: string }>(
      '/auth/verify-reset-otp',
      { method: 'POST', body: JSON.stringify(payload) }
    ),
  authResetPassword: (payload: { reset_token: string; new_password: string }) =>
    request<{ reset: boolean; message: string }>('/auth/reset-password', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  authLogin: (payload: { email: string; password: string }) =>
    request<AuthUser>('/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  authLogout: () => request<{ authenticated: boolean; status: string }>('/auth/logout', { method: 'POST' }),
  getServicesStatus: () => request<ServicesStatus>('/services/status'),
  getDashboardSummary: () => request<DashboardSummary>('/dashboard/summary'),
  getProblems: () => request<ProblemSpec[]>('/problems'),
  getProblem: (id: string) => request<ProblemSpec>(`/problems/${id}`),
  createValidationSession: (payload: {
    problem_id: string;
    source_code: string;
    test_count: number;
    seed: number;
    selected_strategies?: string[];
    ai_analysis_enabled: boolean;
    mistake_prioritization_enabled: boolean;
    minimization_enabled: boolean;
    label?: string;
  }) =>
    request<ValidationSession>('/validation/sessions', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getValidationSession: (sessionId: string) =>
    request<ValidationSession>(`/validation/sessions/${sessionId}`),
  revalidateSession: (
    sessionId: string,
    payload: {
      source_code: string;
      test_count: number;
      seed: number;
      ai_analysis_enabled: boolean;
      mistake_prioritization_enabled: boolean;
      minimization_enabled: boolean;
    }
  ) =>
    request<{ previous_session_id: string; previous_verdict: string; new_session: ValidationSession }>(
      `/validation/sessions/${sessionId}/revalidate`,
      { method: 'POST', body: JSON.stringify(payload) }
    ),
  evaluateTestSuite: (payload: {
    problem_id: string;
    mutants: MutantInput[];
    test_count: number;
    seed: number;
    ai_analysis_enabled: boolean;
  }) =>
    request<ValidationSession>('/test-suites/evaluate', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  exportUrl: (sessionId: string, format: 'json' | 'txt' | 'md') =>
    `${API_BASE}/test-suites/${sessionId}/export?format=${format}`,
  getMistakes: () => request<MistakeRecord[]>('/mistakes'),
  updateMistake: (
    mistakeId: string,
    payload: { correction_status?: string; classification_status?: string; category?: string }
  ) =>
    request<MistakeRecord>(`/mistakes/${mistakeId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  getHistory: (mode?: string, opts?: { limit?: number; offset?: number }) => {
    const params = new URLSearchParams();
    if (mode) params.set('mode', mode);
    if (opts?.limit !== undefined) params.set('limit', String(opts.limit));
    if (opts?.offset !== undefined) params.set('offset', String(opts.offset));
    const qs = params.toString();
    return request<ValidationSession[]>(qs ? `/history?${qs}` : '/history');
  },

  // Event-driven PAYG async job queue endpoints
  submitAsyncValidationJob: (
    payload: {
      problem_id: string;
      source_code: string;
      test_count: number;
      seed: number;
      selected_strategies?: string[];
      ai_analysis_enabled: boolean;
      mistake_prioritization_enabled: boolean;
      minimization_enabled: boolean;
      label?: string;
    },
    idempotencyKey?: string
  ) =>
    request<AsyncJobStatus>('/jobs/validation', {
      method: 'POST',
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      body: JSON.stringify(payload),
    }),
  submitAsyncTestSuiteJob: (
    payload: {
      problem_id: string;
      mutants: MutantInput[];
      test_count: number;
      seed: number;
      ai_analysis_enabled: boolean;
    },
    idempotencyKey?: string
  ) =>
    request<AsyncJobStatus>('/jobs/test-suites', {
      method: 'POST',
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      body: JSON.stringify(payload),
    }),
  getAsyncJob: (jobId: string) => request<AsyncJobStatus>(`/jobs/${jobId}`),
  cancelAsyncJob: (jobId: string) =>
    request<AsyncJobStatus>(`/jobs/${jobId}/cancel`, { method: 'POST' }),
  getIntegrationsStatus: () => request<IntegrationsStatusResponse>('/integrations/status'),
  listImportedProblems: () =>
    request<{ imports: ImportedProblemRecord[] }>('/integrations/problems/imports'),
  importExternalProblem: (payload: {
    platform?: string;
    url?: string;
    payload?: Record<string, unknown>;
  }) =>
    request<{ status: string; import: ImportedProblemRecord & { action: string } }>(
      '/integrations/problems/import',
      { method: 'POST', body: JSON.stringify(payload) }
    ),
  getGitHubStatus: () => request<GitHubConnectionResponse>('/integrations/github/status'),
  disconnectGitHub: () =>
    request<{ provider: string; status: string }>('/integrations/github/disconnect', {
      method: 'POST',
    }),
};

export async function pollAsyncJobUntilDone(
  jobId: string,
  onStatus?: (job: AsyncJobStatus) => void,
  pollIntervalMs = 2000,
  timeoutMs = 240000
): Promise<ValidationSession> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const job = await api.getAsyncJob(jobId);
    onStatus?.(job);
    if (job.status === 'completed' || job.status === 'partially_completed') {
      if (job.session) {
        return job.session;
      }
      if (job.session_id) {
        return api.getValidationSession(job.session_id);
      }
      throw new Error('Validation job finished without an attached session.');
    }
    if (job.status === 'failed' || job.status === 'cancelled') {
      const code = job.error?.code || (job.status === 'cancelled' ? 'JOB_CANCELLED' : 'JOB_FAILED');
      const msg =
        typeof job.error?.message === 'string' && job.error.message.trim()
          ? job.error.message.trim()
          : `Validation job ${job.status}.`;
      throw new ApiError(msg, {
        status: 503,
        code,
        kind: classifyErrorKind(503, code),
      });
    }
    await new Promise((resolve) => setTimeout(resolve, pollIntervalMs));
  }
  throw new ApiError('Timed out waiting for on-demand validation worker.', {
    status: 504,
    code: 'WORKER_POLL_TIMEOUT',
    kind: 'timeout',
  });
}
