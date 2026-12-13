import type {
  AuthUser,
  DashboardSummary,
  MistakeRecord,
  MutantInput,
  ProblemSpec,
  ServicesStatus,
  ValidationSession,
} from '../types/contracts';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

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
};
