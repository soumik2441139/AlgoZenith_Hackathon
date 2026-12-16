import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api, formatErrorForDisplay, mergeRequestHeaders } from './api';

function mockFetchOk(payload: unknown = { ok: true }) {
  return vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => {
    return new Response(JSON.stringify(payload), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
}

function getHeader(init: RequestInit | undefined, name: string): string | null {
  if (!init?.headers) return null;
  return new Headers(init.headers).get(name);
}

describe('API client header merging and error serialization', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('includes Content-Type: application/json and credentials: include on normal JSON POST', async () => {
    const fetchMock = mockFetchOk({ session_id: 'ses_1' });
    vi.stubGlobal('fetch', fetchMock);

    await api.createValidationSession({
      problem_id: 'max-element-negative',
      source_code: 'int main(){}',
      test_count: 5,
      seed: 42,
      ai_analysis_enabled: false,
      mistake_prioritization_enabled: true,
      minimization_enabled: true,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0];
    expect(init?.credentials).toBe('include');
    expect(init?.method).toBe('POST');
    expect(getHeader(init, 'Content-Type')).toBe('application/json');
  });

  it('preserves BOTH Content-Type and Idempotency-Key on async Programmer Mode submission', async () => {
    const fetchMock = mockFetchOk({ job_id: 'job_prog_1', status: 'queued' });
    vi.stubGlobal('fetch', fetchMock);

    await api.submitAsyncValidationJob(
      {
        problem_id: 'max-element-negative',
        source_code: 'int main(){}',
        test_count: 5,
        seed: 42,
        ai_analysis_enabled: false,
        mistake_prioritization_enabled: true,
        minimization_enabled: true,
      },
      'idem-prog-123'
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/jobs\/validation$/);
    expect(init?.credentials).toBe('include');
    expect(getHeader(init, 'Content-Type')).toBe('application/json');
    expect(getHeader(init, 'Idempotency-Key')).toBe('idem-prog-123');
  });

  it('preserves BOTH Content-Type and Idempotency-Key on async Problem Setter submission', async () => {
    const fetchMock = mockFetchOk({ job_id: 'job_ps_1', status: 'queued' });
    vi.stubGlobal('fetch', fetchMock);

    await api.submitAsyncTestSuiteJob(
      {
        problem_id: 'max-element-negative',
        mutants: [{ mutant_id: 'm1', name: 'M1', category: 'incorrect_initialization', source_code: 'int main(){}' }],
        test_count: 5,
        seed: 42,
        ai_analysis_enabled: false,
      },
      'idem-ps-456'
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/jobs\/test-suites$/);
    expect(init?.credentials).toBe('include');
    expect(getHeader(init, 'Content-Type')).toBe('application/json');
    expect(getHeader(init, 'Idempotency-Key')).toBe('idem-ps-456');
  });

  it('preserves structured API error formatting without [object Object]', async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          detail: [{ loc: ['body', 'test_count'], msg: 'Input should be less than or equal to 32' }],
        }),
        { status: 422, headers: { 'Content-Type': 'application/json' } }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    let caught: unknown = null;
    try {
      await api.submitAsyncValidationJob(
        {
          problem_id: 'max-element-negative',
          source_code: 'int main(){}',
          test_count: 50,
          seed: 42,
          ai_analysis_enabled: false,
          mistake_prioritization_enabled: true,
          minimization_enabled: true,
        },
        'idem-err-1'
      );
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(ApiError);
    const displayed = formatErrorForDisplay(caught);
    expect(displayed).toContain('VALIDATION_ERROR');
    expect(displayed).toContain('test_count: Input should be less than or equal to 32');
    expect(displayed).not.toContain('[object Object]');
  });

  it('merges plain objects, Headers instances, and tuples while preserving custom headers and explicit Content-Type', () => {
    // Plain object with auth + CSRF + idempotency
    const h1 = mergeRequestHeaders({
      Authorization: 'Bearer tok_123',
      'X-CSRF-Token': 'csrf_abc',
      'Idempotency-Key': 'idem_1',
    });
    expect(h1.get('Content-Type')).toBe('application/json');
    expect(h1.get('Authorization')).toBe('Bearer tok_123');
    expect(h1.get('X-CSRF-Token')).toBe('csrf_abc');
    expect(h1.get('Idempotency-Key')).toBe('idem_1');

    // Headers instance
    const inputHeaders = new Headers();
    inputHeaders.set('X-Custom-Header', 'custom-val');
    inputHeaders.set('Idempotency-Key', 'idem_2');
    const h2 = mergeRequestHeaders(inputHeaders);
    expect(h2.get('Content-Type')).toBe('application/json');
    expect(h2.get('X-Custom-Header')).toBe('custom-val');
    expect(h2.get('Idempotency-Key')).toBe('idem_2');

    // Tuple array
    const h3 = mergeRequestHeaders([['X-Trace-Id', 'trace_9']]);
    expect(h3.get('Content-Type')).toBe('application/json');
    expect(h3.get('X-Trace-Id')).toBe('trace_9');

    // Caller-provided Content-Type (case-insensitive) must NOT be overwritten
    const h4 = mergeRequestHeaders({ 'content-type': 'text/plain; charset=utf-8' });
    expect(h4.get('Content-Type')).toBe('text/plain; charset=utf-8');
  });
});
