import type {
  AsyncJobStatus,
  AuthUser,
  DashboardSummary,
  MistakeRecord,
  MutantInput,
  ProblemSpec,
  ServicesStatus,
  ValidationSession,
} from '../types/contracts';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
export const ASYNC_JOBS_ENABLED = import.meta.env.VITE_ASYNC_JOBS === 'true';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const errBody = await res.json();
      message = errBody?.detail?.message || errBody?.detail || message;
    } catch {
      // keep default message
    }
    throw new Error(message);
  }
  return res.json() as Promise<T>;
}

export const api = {
  authMe: () => request<AuthUser>('/auth/me'),
  authRegister: (payload: { email: string; display_name: string; password: string }) =>
    request<AuthUser>('/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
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
  getHistory: (mode?: string) =>
    request<ValidationSession[]>(mode ? `/history?mode=${encodeURIComponent(mode)}` : '/history'),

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
      throw new Error(job.error?.message || `Validation job ${job.status}.`);
    }
    await new Promise((resolve) => setTimeout(resolve, pollIntervalMs));
  }
  throw new Error('Timed out waiting for on-demand validation worker.');
}
