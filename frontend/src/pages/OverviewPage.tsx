import { useCallback, useEffect, useState, type MouseEvent } from 'react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { RefreshCw, XCircle } from 'lucide-react';
import {
  Bar,
  BarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api, formatErrorForDisplay } from '../services/api';
import { EmptyState, formatCategory, SimulatedBadge, VerdictBadge } from '../components/Badges';
import { MousePhysicsField } from '../components/effects/MousePhysicsField';
import {
  consumeProfileOverviewTransition,
  PROFILE_TRANSITION_EVENT,
  ProfileToOverviewTransition,
  type ProfileTransitionPayload,
} from '../components/preloaders/ProfileToOverviewTransition';

export function OverviewPage() {
  const [transitionHandle, setTransitionHandle] = useState<string | null>(() => {
    const pending = consumeProfileOverviewTransition();
    return pending ? pending.operatorHandle : null;
  });

  useEffect(() => {
    const onTransition = (evt: Event) => {
      const detail = (evt as CustomEvent<ProfileTransitionPayload>).detail;
      consumeProfileOverviewTransition();
      setTransitionHandle(detail?.operatorHandle || '@DEV_01');
    };
    window.addEventListener(PROFILE_TRANSITION_EVENT, onTransition);
    return () => window.removeEventListener(PROFILE_TRANSITION_EVENT, onTransition);
  }, []);

  const handleTransitionDone = useCallback(() => {
    setTransitionHandle(null);
  }, []);

  const handleBentoMove = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty('--mx', `${(((e.clientX - rect.left) / rect.width) * 100).toFixed(1)}%`);
    e.currentTarget.style.setProperty('--my', `${(((e.clientY - rect.top) / rect.height) * 100).toFixed(1)}%`);
    e.currentTarget.style.setProperty('--cell-glow', '1');
  };

  const handleBentoLeave = (e: MouseEvent<HTMLDivElement>) => {
    e.currentTarget.style.setProperty('--cell-glow', '0');
  };

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ['dashboard-summary'],
    queryFn: api.getDashboardSummary,
  });
  const { data: svcStatus } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
    retry: 1,
  });
  const { data: authUser } = useQuery({
    queryKey: ['auth-me'],
    queryFn: api.authMe,
    retry: false,
  });

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-28 animate-pulse border-2 border-border-strong bg-surface" />
        <div className="h-56 animate-pulse border-2 border-border-strong bg-surface" />
      </div>
    );
  }

  if (error || !data) {
    return (
      <EmptyState
        icon={<XCircle className="h-8 w-8 text-fail" />}
        title="BACKEND UNAVAILABLE"
        description={`Could not load overview telemetry from CodeDNA backend. (${formatErrorForDisplay(error)})`}
        action={
          <button
            type="button"
            onClick={() => refetch()}
            className="inline-flex items-center gap-1.5 border-2 border-border-strong bg-elevated px-3 py-1.5 text-xs uppercase hover:border-signal-orange"
          >
            <RefreshCw className="h-3.5 w-3.5" /> RETRY
          </button>
        }
      />
    );
  }

  const latestSession = data.recent_sessions[0];
  const latestCe = data.recent_counterexamples[0];
  const chartData = data.mistake_distribution.map((item) => ({
    name: formatCategory(item.category),
    count: item.count,
  }));

  return (
    <div className="relative space-y-6">
      <MousePhysicsField />
      {transitionHandle && (
        <ProfileToOverviewTransition
          operatorHandle={transitionHandle}
          onComplete={handleTransitionDone}
        />
      )}
      <div className="relative z-10 flex flex-wrap items-center justify-between gap-2 border-2 border-light-outline bg-light-surface px-4 py-2.5 text-xs dark:border-dark-outline dark:bg-dark-surface">
        <span className="font-mono font-semibold text-ink">
          Don&apos;t let AI solve your problem. Let it challenge your solution.
        </span>
        <div className="flex items-center gap-3">
          <span className="font-mono text-[11px] uppercase text-signal-orange">
            // ADVERSARIAL C++17 LAB
          </span>
          <button
            type="button"
            onClick={() => {
              const raw = authUser?.authenticated
                ? authUser.display_name || authUser.email || '@DEV_01'
                : '@DEV_01';
              const normalized = raw.startsWith('@')
                ? raw.toUpperCase()
                : `@${raw.split('@')[0].replace(/[^a-zA-Z0-9_]/g, '_').slice(0, 14).toUpperCase() || 'DEV_01'}`;
              setTransitionHandle(normalized);
            }}
            className="hidden border border-border-strong bg-elevated px-2 py-0.5 font-mono text-[10px] uppercase text-ink-muted transition-colors hover:border-signal-orange hover:text-signal-orange sm:inline-flex"
          >
            REPLAY INTRO
          </button>
        </div>
      </div>

      {/* Mobile Quick CTA (Stitch 04_overview.html) */}
      <Link
        to="/workspace"
        className="split-cap-btn inline-flex h-11 w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline lg:hidden"
      >
        <span className="flex w-11 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-base font-bold text-on-signal-orange dark:border-dark-outline">
          +
        </span>
        <span className="flex flex-1 items-center justify-center bg-light-primary px-4 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
          New Adversarial Challenge
        </span>
      </Link>

      {/* 2x2 ZERO-GAP BRUTALIST TELEMETRY BENTO (UPDATED STITCH 02_overview.html WITH BENTO PHYSICS) */}
      <div className="relative z-10 grid grid-cols-2 border-2 border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface lg:grid-cols-4">
        <div
          onMouseMove={handleBentoMove}
          onMouseLeave={handleBentoLeave}
          className="bento-physics-cell border-b-2 border-r-2 border-light-outline p-3 sm:p-4 dark:border-dark-outline lg:border-b-0"
        >
          <span className="bento-reticle left-1.5 top-1.5 border-l-2 border-t-2 border-signal-orange" />
          <span className="bento-reticle bottom-1.5 right-1.5 border-b-2 border-r-2 border-signal-orange" />
          <div className="text-[10px] sm:text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
            Validation Sessions
          </div>
          <div className="tabular-nums mt-1 font-display text-2xl sm:text-4xl font-bold text-ink">
            {data.total_sessions}
          </div>
          <div className="mt-1 text-[10px] sm:text-[11px] font-semibold uppercase text-pass">
            RECORDED RUNS
          </div>
        </div>

        <div
          onMouseMove={handleBentoMove}
          onMouseLeave={handleBentoLeave}
          className="bento-physics-cell border-b-2 border-light-outline p-3 sm:p-4 dark:border-dark-outline lg:border-b-0 lg:border-r-2"
        >
          <span className="bento-reticle left-1.5 top-1.5 border-l-2 border-t-2 border-signal-orange" />
          <span className="bento-reticle bottom-1.5 right-1.5 border-b-2 border-r-2 border-signal-orange" />
          <div className="text-[10px] sm:text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
            COUNTEREXAMPLES
          </div>
          <div className="tabular-nums mt-1 font-display text-2xl sm:text-4xl font-bold text-signal-orange">
            {data.verified_failures_discovered}
          </div>
          <div className="mt-1 text-[10px] sm:text-[11px] font-semibold uppercase text-ink-muted">
            VERIFIED
          </div>
        </div>

        <div
          onMouseMove={handleBentoMove}
          onMouseLeave={handleBentoLeave}
          className="bento-physics-cell border-r-2 border-light-outline p-3 sm:p-4 dark:border-dark-outline"
        >
          <span className="bento-reticle left-1.5 top-1.5 border-l-2 border-t-2 border-signal-orange" />
          <span className="bento-reticle bottom-1.5 right-1.5 border-b-2 border-r-2 border-signal-orange" />
          <div className="text-[10px] sm:text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
            TESTS EXECUTED
          </div>
          <div className="tabular-nums mt-1 font-display text-2xl sm:text-4xl font-bold text-ink">
            {data.total_tests_executed}
          </div>
          <div className="mt-1 text-[10px] sm:text-[11px] font-semibold uppercase text-ink-muted">
            ISOLATED C++17 CASES
          </div>
        </div>

        <div className="p-3 sm:p-4">
          <div className="text-[10px] sm:text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
            MISTAKE CLUSTERS
          </div>
          <div className="tabular-nums mt-1 font-display text-2xl sm:text-4xl font-bold text-ink">
            {data.recurring_mistake_categories}
          </div>
          <div className="mt-1 text-[10px] sm:text-[11px] font-semibold uppercase text-fail">
            {data.resolved_counterexamples} RESOLVED
          </div>
        </div>
      </div>

      {/* BLUEPRINT TOPOLOGY & INVERTED TERMINAL.SYS (EXACT STITCH 02_overview.html) */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="border-2 border-light-outline bg-light-surface p-4 dark:border-dark-outline dark:bg-dark-surface lg:col-span-2">
          <div className="mb-3 flex items-center justify-between border-b border-border pb-2">
            <span className="text-xs font-semibold uppercase tracking-wider">
              // ACTIVE_PIPELINE_TOPOLOGY
            </span>
            <span className="text-xs font-semibold uppercase text-signal-orange">
              {svcStatus?.validation_engine.execution_provider?.toUpperCase() || 'DOCKER'} //{' '}
              {(svcStatus?.validation_engine.status || 'CHECKING').toUpperCase()}
            </span>
          </div>

          <svg viewBox="0 0 680 180" className="h-auto w-full" aria-label="Command Center Pipeline Graph">
            <line x1="140" y1="90" x2="260" y2="50" stroke="#EA580C" strokeWidth="2" className="animate-packet" />
            <line x1="140" y1="90" x2="260" y2="130" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="1.5" strokeDasharray="5 5" />
            <line x1="400" y1="50" x2="520" y2="90" stroke="#EA580C" strokeWidth="2" className="animate-packet" />
            <line x1="400" y1="130" x2="520" y2="90" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="1.5" strokeDasharray="5 5" />

            <rect x="20" y="66" width="120" height="48" className="fill-light-surface stroke-light-outline dark:fill-dark-surface dark:stroke-dark-outline" strokeWidth="2" />
            <text x="32" y="94" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">
              {latestSession ? latestSession.problem_id.slice(0, 12).toUpperCase() : 'SOURCE_CPP17'}
            </text>

            <rect x="260" y="26" width="140" height="48" className="fill-light-primary stroke-light-outline dark:fill-dark-surface-container dark:stroke-dark-outline" strokeWidth="2" />
            <text x="274" y="54" className="fill-light-on-primary font-mono text-[11px] font-bold dark:fill-dark-on-surface">
              STRESS_ORACLE
            </text>

            <rect x="260" y="106" width="140" height="48" className="fill-light-surface stroke-light-outline dark:fill-dark-surface dark:stroke-dark-outline" strokeWidth="2" />
            <text x="274" y="134" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">
              MUTATION_SUITE
            </text>

            <rect x="520" y="66" width="140" height="48" className="fill-light-surface stroke-light-outline dark:fill-dark-surface dark:stroke-dark-outline" strokeWidth="2" />
            <text x="534" y="94" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">
              {data.verified_failures_discovered > 0
                ? `${data.verified_failures_discovered} COUNTEREX`
                : 'VERDICT_GATE'}
            </text>
          </svg>
        </div>

        {/* Inverted terminal.sys console card */}
        <div className="flex flex-col justify-between border-2 border-light-outline bg-light-primary p-4 text-light-on-primary dark:border-dark-outline dark:bg-dark-surface-container dark:text-dark-on-surface">
          <div className="flex items-center justify-between border-b border-border pb-2">
            <span className="text-xs font-semibold uppercase tracking-wider">terminal.sys</span>
            <span className="text-xs font-semibold uppercase text-signal-orange">
              TICK:{String(data.total_sessions).padStart(4, '0')}
            </span>
          </div>
          <div className="space-y-1.5 py-4 text-xs">
            <div>&gt; [API] {svcStatus?.backend.status || 'checking'} // db:{svcStatus?.database.engine || 'sqlite'}</div>
            <div>
              &gt; [AI] {svcStatus?.ai_service.provider_mode || svcStatus?.ai_service.status || 'checking'}
            </div>
            <div>
              &gt; [LAST]{' '}
              {latestSession
                ? `${latestSession.session_id} -> ${latestSession.verdict || latestSession.workflow_status}`
                : 'Awaiting first validation run'}
              <span className="animate-blink ml-1 inline-block h-3 w-2 bg-signal-orange align-middle" />
            </div>
          </div>
          <Link
            to={latestSession ? `/history?session=${encodeURIComponent(latestSession.session_id)}` : '/workspace'}
            className="text-xs font-bold uppercase text-signal-orange hover:underline"
          >
            {latestSession ? 'OPEN INVESTIGATION →' : 'LAUNCH WORKSPACE →'}
          </Link>
        </div>
      </div>

      {/* RECENT VERIFIED SESSIONS & COUNTEREXAMPLES TABLE */}
      <div className="overflow-x-auto border-2 border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface">
        <div className="flex items-center justify-between border-b-2 border-light-outline bg-light-surface-container-low p-3 dark:border-dark-outline dark:bg-dark-surface-container">
          <span className="text-xs font-semibold uppercase tracking-wider">
            // RECENT_VALIDATION_SESSIONS
          </span>
          <Link to="/history" className="text-xs font-bold uppercase text-signal-orange hover:underline">
            VIEW ALL →
          </Link>
        </div>

        {data.recent_sessions.length === 0 ? (
          <div className="p-8 text-center">
            <div className="text-xs font-bold uppercase text-ink">
              YOUR FIRST DISCOVERY STARTS HERE.
            </div>
            <p className="mt-1 text-xs text-ink-muted">
              Submit a C++17 solution in Programmer Workspace to run adversarial validation.
            </p>
            <Link
              to="/workspace"
              className="split-cap-btn mt-4 inline-flex items-stretch border-2 border-light-outline text-xs font-bold uppercase dark:border-dark-outline"
            >
              <span className="flex w-8 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline">
                →
              </span>
              <span className="bg-light-primary px-3.5 py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                Challenge First Solution
              </span>
            </Link>
          </div>
        ) : (
          <>
          {/* Mobile Stitch Card List (< md) */}
          <div className="divide-y-2 divide-light-outline dark:divide-dark-outline md:hidden">
            {data.recent_sessions.map((s) => (
              <Link
                key={s.session_id}
                to={`/history?session=${encodeURIComponent(s.session_id)}`}
                className="block space-y-2 p-4 hover:bg-elevated"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-xs font-bold text-signal-orange">
                    {s.session_id}
                  </span>
                  <VerdictBadge verdict={s.verdict} />
                </div>
                <div className="text-xs font-semibold text-ink">{s.problem_title}</div>
                <div className="flex items-center justify-between border-t border-border pt-2 font-mono text-[11px] text-ink-muted">
                  <span className="uppercase">{s.mode.replace('_', ' ')}</span>
                  <span className="tabular-nums">
                    TESTS: {s.summary_metrics.tests_executed ?? '—'} · {s.is_simulated ? 'SIM' : 'REAL'}
                  </span>
                </div>
              </Link>
            ))}
          </div>

          {/* Desktop Table (md+) */}
          <table className="hidden w-full border-collapse text-left text-xs md:table">
            <thead>
              <tr className="border-b-2 border-light-outline dark:border-dark-outline">
                <th className="p-3 font-semibold uppercase">RUN ID</th>
                <th className="p-3 font-semibold uppercase">PROBLEM</th>
                <th className="p-3 font-semibold uppercase">MODE</th>
                <th className="p-3 font-semibold uppercase">TESTS</th>
                <th className="p-3 font-semibold uppercase">VERDICT</th>
                <th className="p-3 font-semibold uppercase">SOURCE</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {data.recent_sessions.map((s) => (
                <tr key={s.session_id} className="hover:bg-elevated">
                  <td className="p-3 font-mono">
                    <Link
                      to={`/history?session=${encodeURIComponent(s.session_id)}`}
                      className="text-signal-orange hover:underline"
                    >
                      {s.session_id}
                    </Link>
                  </td>
                  <td className="p-3">{s.problem_title}</td>
                  <td className="p-3 uppercase text-ink-muted">{s.mode.replace('_', ' ')}</td>
                  <td className="tabular-nums p-3">{s.summary_metrics.tests_executed ?? '—'}</td>
                  <td className="p-3">
                    <VerdictBadge verdict={s.verdict} />
                  </td>
                  <td className="p-3">
                    {s.is_simulated ? (
                      <SimulatedBadge isSimulated />
                    ) : (
                      <span className="uppercase text-pass">REAL</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </>
        )}
      </div>

      {/* MISTAKE DISTRIBUTION & LATEST COUNTEREXAMPLE */}
      {chartData.length > 0 && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div className="border-2 border-light-outline bg-light-surface p-4 dark:border-dark-outline dark:bg-dark-surface">
            <div className="mb-3 flex items-center justify-between border-b border-border pb-2">
              <span className="text-xs font-semibold uppercase">// MISTAKE_DISTRIBUTION</span>
              <Link to="/mistakes" className="text-xs font-bold uppercase text-signal-orange hover:underline">
                OPEN GRAPH →
              </Link>
            </div>
            <div className="h-52 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData} layout="vertical" margin={{ left: 16, right: 16 }}>
                  <XAxis type="number" stroke="#A3A098" fontSize={11} allowDecimals={false} />
                  <YAxis type="category" dataKey="name" stroke="#A3A098" fontSize={11} width={140} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: '#141414',
                      border: '2px solid #F2EFE6',
                      borderRadius: '0px',
                      fontSize: '12px',
                      color: '#F2EFE6',
                    }}
                  />
                  <Bar dataKey="count" fill="#EA580C" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {latestCe && (
            <div className="border-2 border-light-outline bg-light-surface p-4 dark:border-dark-outline dark:bg-dark-surface">
              <div className="mb-3 flex items-center justify-between border-b border-border pb-2">
                <span className="text-xs font-semibold uppercase">// LATEST_COUNTEREXAMPLE</span>
                <span className="text-xs font-bold uppercase text-fail">{formatCategory(latestCe.category)}</span>
              </div>
              <div className="text-xs text-ink-muted">
                {latestCe.problem_id} // {latestCe.verified_behavior}
              </div>
              {latestCe.counterexample_input && (
                <pre className="mt-3 overflow-x-auto border-2 border-border-strong bg-canvas p-3 text-xs text-fail">
                  {latestCe.counterexample_input}
                </pre>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
