import type {
  DashboardSummary,
  MistakeRecord,
  MutantInput,
  ProblemSpec,
  ServicesStatus,
  ValidationSession,
} from '../types/contracts';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

function getVisitorProfileId(): string {
  const key = 'codedna_visitor_profile_id';
  try {
    let id = window.localStorage.getItem(key);
    if (!id) {
      const rand =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID().replace(/-/g, '').slice(0, 16)
          : Math.random().toString(36).slice(2, 14);
      id = `vis_${rand}`;
      window.localStorage.setItem(key, id);
    }
    return id;
  } catch {
    return 'default_demo';
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      'Content-Type': 'application/json',
      'X-Profile-ID': getVisitorProfileId(),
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
    `${API_BASE}/test-suites/${sessionId}/export?format=${format}&profile_id=${encodeURIComponent(getVisitorProfileId())}`,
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
