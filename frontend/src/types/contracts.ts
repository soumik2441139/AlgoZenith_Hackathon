export type Verdict =
  | 'no_failure_found'
  | 'verified_failure_found'
  | 'compilation_error'
  | 'runtime_error'
  | 'time_limit_exceeded'
  | 'inconclusive'
  | 'infrastructure_failure'
  | 'partially_completed';

export type TestVerdict =
  | 'pass'
  | 'fail'
  | 'compilation_error'
  | 'runtime_error'
  | 'time_limit_exceeded'
  | 'inconclusive'
  | 'not_executed';

export type CorrectionStatus = 'unresolved' | 'resolved' | 'reoccurred';
export type ClassificationStatus = 'confirmed' | 'inferred' | 'manually_corrected';

export interface SampleCase {
  input: string;
  output: string;
  explanation?: string | null;
}

export interface TestStrategy {
  strategy_id: string;
  name: string;
  description: string;
  priority: number;
  target_category?: string | null;
  source?: string;
}

export interface MutantInput {
  mutant_id: string;
  name: string;
  category: string;
  source_code: string;
}

export interface ProblemSpec {
  schema_version: string;
  problem_id: string;
  title: string;
  difficulty: string;
  category: string;
  statement: string;
  input_format: string;
  output_format: string;
  constraints: string[];
  formal_schema: Record<string, unknown>;
  sample_cases: SampleCase[];
  default_strategies: TestStrategy[];
  supported_languages: string[];
  flawed_candidate?: string;
  extra_mutants?: MutantInput[];
  is_curated: boolean;
}

export interface Counterexample {
  original_input: string;
  reduced_input: string;
  reduction_succeeded: boolean;
  original_complexity?: number | null;
  reduced_complexity?: number | null;
  reduction_attempts?: number | null;
  budget_exhausted?: boolean;
  complexity_metric_name?: string | null;
}

export interface ExecutionResult {
  test_id: string;
  strategy_id: string;
  input_data: string;
  expected_output?: string | null;
  actual_output?: string | null;
  verdict: TestVerdict;
  execution_status: string;
  runtime_ms?: number | null;
  memory_kb?: number | null;
  diagnostics?: string | null;
  counterexample?: Counterexample | null;
}

export interface SuspectedWeakness {
  category: string;
  description: string;
  suggested_strategy_id?: string | null;
  related_test_id?: string | null;
  verification_status: string;
}

export interface AIAnalysis {
  schema_version: string;
  suspected_weaknesses: SuspectedWeakness[];
  recommended_strategies: TestStrategy[];
  verification_status: string;
  provider?: string | null;
  model?: string | null;
  summary?: string | null;
  diagnostics?: string | null;
  data_source: string;
  is_simulated: boolean;
}

export interface ProgressiveHint {
  level: number;
  title: string;
  content: string;
}

export interface Explanation {
  schema_version: string;
  what_failed: string;
  expected_behavior: string;
  observed_behavior: string;
  investigation_guidance: string;
  progressive_hints: ProgressiveHint[];
  exposing_input?: string | null;
  inferred_assumption?: string | null;
  suggested_category?: string | null;
  verification_status: string;
  evidence_diagnosis?: Record<string, unknown> | null;
  data_source: string;
  is_simulated: boolean;
}

export interface WorkflowStage {
  stage: string;
  label: string;
  status: 'pending' | 'running' | 'completed' | 'skipped' | 'failed';
  detail?: string | null;
}

export interface MutantSummary {
  mutant_id: string;
  name: string;
  category: string;
  compile_status: 'compiled' | 'compilation_error' | 'inconclusive' | 'not_attempted';
  detected: boolean;
  detected_by_test_ids: string[];
  status: 'detected' | 'surviving' | 'compilation_invalid' | 'inconclusive';
}

export interface MatrixRow {
  test_id: string;
  strategy_id: string;
  input_preview: string;
  cells: Record<string, 'detected' | 'no_failure' | 'inconclusive' | 'not_executed'>;
}

export interface StructuredError {
  code: string;
  message: string;
  service: string;
  retryable?: boolean;
  details?: Record<string, unknown>;
  timestamp?: string;
}

export interface MutationReport {
  schema_version: string;
  total_mutants: number;
  executable_mutants: number;
  compilation_invalid_mutants: number;
  detected_mutants: number;
  surviving_mutants: number;
  inconclusive_mutants?: number;
  complete?: boolean;
  mutation_detection_rate_available?: boolean;
  mutation_detection_rate: number | null;
  tests_generated: number;
  tests_executed: number;
  mutants: MutantSummary[];
  matrix: MatrixRow[];
  diagnostics?: string | null;
  error?: StructuredError | null;
  is_simulated: boolean;
  data_source: string;
}

export interface AuthUser {
  authenticated: boolean;
  is_anonymous: boolean;
  user_id?: string | null;
  email?: string | null;
  display_name?: string | null;
}

export interface ValidationSession {
  session_id: string;
  submission_id?: string | null;
  problem_id: string;
  problem_title: string;
  profile_id: string;
  mode: 'programmer' | 'problem_setter';
  workflow_status: string;
  verdict?: Verdict | null;
  config: Record<string, unknown>;
  stages: WorkflowStage[];
  service_status: Record<string, string>;
  summary_metrics: {
    tests_executed?: number;
    tests_passed?: number;
    tests_failed?: number;
    tests_inconclusive?: number;
    tests_reference_failed?: number;
    tests_infrastructure_failed?: number;
    tests_budget_exhausted?: number;
    tests_unexecuted?: number;
    counterexample_verified?: boolean;
    duration_ms?: number | null;
    strategies_used?: string[];
    seed?: number | null;
    runtime_info?: string | null;
    diagnostics?: string | null;
    mutation_detection_rate?: number;
    detected_mutants?: number;
    executable_mutants?: number;
    surviving_mutants?: number;
  };
  explanation?: Explanation | null;
  error?: {
    code: string;
    message: string;
    service: string;
    retryable?: boolean;
  } | null;
  submission?: {
    submission_id: string;
    revision_number: number;
    parent_submission_id?: string | null;
    language: string;
    label?: string | null;
    source_code: string;
    created_at?: string | null;
  };
  results?: ExecutionResult[];
  ai_analysis?: AIAnalysis | null;
  mutation_report?: MutationReport | null;
  is_simulated: boolean;
  data_source: string;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface MistakeRecord {
  mistake_id: string;
  fingerprint: string;
  profile_id: string;
  category: string;
  problem_id: string;
  submission_id: string;
  session_id: string;
  last_session_id: string;
  affected_problems: string[];
  counterexample_input?: string | null;
  verified_behavior?: string | null;
  inferred_explanation?: string | null;
  hints: string[];
  classification_status: ClassificationStatus;
  correction_status: CorrectionStatus;
  recurrence_count: number;
  is_simulated: boolean;
  first_observed_at?: string | null;
  last_observed_at?: string | null;
}

export interface ServicesStatus {
  backend: {
    status: string;
    mode: string;
    environment?: string;
    execution_provider?: string;
    payg_mode?: boolean;
    qstash_enabled?: boolean;
  };
  ai_service: {
    status: string;
    mode: string;
    is_simulated?: boolean;
    configured_url?: string;
    service_available?: boolean;
    provider_mode?: string;
    external_ai_enabled?: boolean;
    credentials_configured?: boolean;
    external_ai_live?: boolean;
    fallback_active?: boolean;
    error?: string;
    details?: Record<string, unknown>;
  };
  validation_engine: {
    status: string;
    mode: string;
    execution_provider?: string;
    dispatch_mode?: string;
    consumer_trigger?: string;
    consumer_job?: string | null;
    is_simulated?: boolean;
    sandbox_ready?: boolean;
    emergency_stop?: boolean;
    configured_url?: string;
    error?: string;
    details?: Record<string, unknown>;
  };
  database: {
    status: string;
    engine: string;
    label?: string;
    location?: string;
    error?: string;
  };
  email_delivery?: {
    status: 'configured' | 'not_configured' | 'degraded' | 'unavailable' | string;
    provider: string;
    verification_required: boolean;
    configured: boolean;
    details?: Record<string, unknown>;
  };
  observability?: {
    provider: string;
    status: 'configured' | 'not_configured' | string;
    environment?: string;
    release?: string;
    note?: string;
  };
  config: {
    use_mock_ai: boolean;
    use_mock_validation: boolean;
    service_timeout_seconds: number;
    max_source_bytes: number;
    execution_provider?: string;
    payg_mode?: boolean;
    qstash_enabled?: boolean;
  };
}

export interface DashboardSummary {
  total_sessions: number;
  verified_failures_discovered: number;
  total_tests_executed: number;
  resolved_counterexamples: number;
  recurring_mistake_categories: number;
  avg_mutation_detection_rate?: number | null;
  mistake_distribution: Array<{ category: string; count: number }>;
  recent_sessions: ValidationSession[];
  recent_counterexamples: Array<{
    mistake_id: string;
    session_id: string;
    problem_id: string;
    category: string;
    counterexample_input?: string | null;
    verified_behavior?: string | null;
    correction_status: CorrectionStatus;
    is_simulated: boolean;
  }>;
}

export interface AsyncJobStatus {
  job_id: string;
  idempotency_key?: string | null;
  profile_id: string;
  problem_id: string;
  mode: 'programmer' | 'problem_setter';
  status: 'queued' | 'starting_worker' | 'running' | 'completed' | 'partially_completed' | 'failed' | 'cancelled';
  session_id?: string | null;
  worker_id?: string | null;
  attempts: number;
  max_attempts: number;
  deadline_seconds: number;
  result_summary?: Record<string, unknown> | null;
  error?: { code?: string; message?: string; retryable?: boolean } | null;
  session?: ValidationSession | null;
  created_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  updated_at?: string | null;
}

export interface IntegrationStatusItem {
  integration_id: string;
  display_name: string;
  category: string;
  readiness: 'ready' | 'configured_awaiting_credentials' | 'foundation_only' | 'disabled' | string;
  enabled: boolean;
  summary: string;
  capabilities: string[];
  missing_configuration: string[];
}

export interface PlatformCapabilityItem {
  platform_id: string;
  display_name: string;
  supports_problem_search: boolean;
  supports_direct_api_metadata: boolean;
  supports_direct_statement_fetch: boolean;
  supports_direct_sample_fetch: boolean;
  supports_competitive_companion_import: boolean;
  supports_manual_structured_import: boolean;
  requires_authentication: boolean;
  rate_limit_note: string;
  data_restrictions: string[];
  known_limitations: string[];
}

export interface IntegrationsStatusResponse {
  integrations: IntegrationStatusItem[];
  platforms: PlatformCapabilityItem[];
}

export interface ImportedProblemRecord {
  import_id: string;
  problem_id: string;
  platform: string;
  external_problem_id: string;
  title: string;
  original_url?: string | null;
  source_attribution: string;
  tags: string[];
  difficulty?: string | null;
  sample_count: number;
  user_modified: boolean;
  imported_at?: string | null;
  updated_at?: string | null;
}

export interface GitHubConnectionResponse {
  integration: IntegrationStatusItem;
  connection: {
    provider: string;
    status: 'connected' | 'disconnected' | 'revoked' | 'expired' | string;
    external_username?: string | null;
    scopes: string[];
    last_synced_at?: string | null;
    revoked_at?: string | null;
    has_token_stored: boolean;
  };
}
