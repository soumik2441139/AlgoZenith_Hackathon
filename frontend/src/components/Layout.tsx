import { useState, type FormEvent, type ReactNode } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  Brain,
  Code2,
  Cpu,
  Dna,
  History,
  LayoutDashboard,
  LogIn,
  LogOut,
  Settings,
  ShieldAlert,
  User,
} from 'lucide-react';
import { api } from '../services/api';

const NAV_ITEMS = [
  { to: '/', label: 'Overview', icon: LayoutDashboard },
  { to: '/workspace', label: 'Programmer Workspace', icon: Code2 },
  { to: '/problem-setter', label: 'Problem Setter', icon: ShieldAlert },
  { to: '/mistakes', label: 'Mistake Memory', icon: Brain },
  { to: '/history', label: 'Validation History', icon: History },
  { to: '/settings', label: 'Settings & Status', icon: Settings },
];

const TITLES: Record<string, string> = {
  '/': 'Overview',
  '/workspace': 'Programmer Workspace',
  '/problem-setter': 'Problem Setter Workspace',
  '/mistakes': 'Persistent Mistake Memory',
  '/history': 'Validation History',
  '/settings': 'Settings & Service Status',
};

function StatusDot({
  status,
  mode,
  label,
  badgeOverride,
  toneOverride,
}: {
  status?: string;
  mode?: string;
  label: string;
  badgeOverride?: string;
  toneOverride?: 'pass' | 'warn' | 'fail';
}) {
  const isOk = status === 'ok';
  const isWarn =
    status === 'degraded' ||
    status === 'not_configured' ||
    status === 'paused' ||
    status === 'disabled' ||
    status === 'starting';
  const tone =
    toneOverride ||
    (isOk ? (mode === 'mock' ? 'warn' : 'pass') : isWarn ? 'warn' : 'fail');
  const dotColor = tone === 'pass' ? 'bg-pass' : tone === 'warn' ? 'bg-warn' : 'bg-fail';
  const badgeText =
    badgeOverride ||
    (isOk
      ? mode === 'mock'
        ? 'MOCK'
        : 'LIVE'
      : status === 'paused'
      ? 'PAUSED'
      : status === 'disabled'
      ? 'FALLBACK'
      : status === 'starting'
      ? 'STARTING'
      : status === 'degraded'
      ? 'DEGRADED'
      : status === 'not_configured'
      ? 'UNSET'
      : 'OFF');
  return (
    <div
      className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2.5 py-1 text-xs"
      title={`${label}: ${status || 'checking'} (${badgeText})`}
    >
      <span className={`h-2 w-2 rounded-full ${dotColor}`} />
      <span className="text-ink-muted">{label}</span>
      <span className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
        {badgeText}
      </span>
    </div>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const location = useLocation();
  const queryClient = useQueryClient();
  const { data: status } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
    refetchInterval: 15000,
    retry: 1,
  });
  const { data: authUser } = useQuery({
    queryKey: ['auth-me'],
    queryFn: api.authMe,
    retry: false,
  });

  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [authError, setAuthError] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);

  const handleAuthSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setAuthBusy(true);
    try {
      if (authMode === 'register') {
        await api.authRegister({ email, display_name: displayName, password });
      } else {
        await api.authLogin({ email, password });
      }
      setAuthModalOpen(false);
      setPassword('');
      queryClient.invalidateQueries();
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : 'Authentication failed.');
    } finally {
      setAuthBusy(false);
    }
  };

  const handleLogout = async () => {
    try {
      await api.authLogout();
    } finally {
      queryClient.setQueryData(['auth-me'], {
        authenticated: false,
        is_anonymous: true,
        user_id: null,
        email: null,
        display_name: 'Anonymous Demo Session',
      });
      await queryClient.resetQueries({ predicate: (q) => q.queryKey[0] !== 'auth-me' });
      await queryClient.invalidateQueries({ queryKey: ['auth-me'] });
    }
  };

  const title = TITLES[location.pathname] || 'CodeDNA';

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      {/* Sidebar */}
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-border bg-surface lg:flex">
        <div className="flex h-14 items-center gap-2.5 border-b border-border px-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-md border border-engine/40 bg-engine/10 text-engine">
            <Dna className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight text-ink">CodeDNA</div>
            <div className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
              Adversarial Lab
            </div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3" aria-label="Main navigation">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                `ui-btn flex items-center gap-2.5 rounded-md px-3 py-2 text-xs font-medium ${
                  isActive
                    ? 'border border-border-strong bg-elevated text-ink'
                    : 'border border-transparent text-ink-muted hover:bg-elevated/60 hover:text-ink'
                }`
              }
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="border-t border-border p-3 text-[11px] text-ink-subtle">
          <div className="flex items-center gap-1.5 font-medium text-ink-muted">
            <Cpu className="h-3.5 w-3.5 text-engine" />
            <span>AI hypothesizes.</span>
          </div>
          <div className="mt-0.5 pl-5">Engine verifies. You learn.</div>
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b border-border bg-surface/95 px-4 backdrop-blur-sm lg:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-7 w-7 items-center justify-center rounded-md border border-engine/40 bg-engine/10 text-engine lg:hidden">
              <Dna className="h-3.5 w-3.5" />
            </div>
            <h1 className="text-sm font-semibold tracking-tight text-ink">{title}</h1>
          </div>

          <div className="flex items-center gap-2 overflow-x-auto">
            {(() => {
              const ai = status?.ai_service;
              const aiFallback =
                (ai?.status === 'ok' || ai?.status === 'disabled') &&
                ai.mode !== 'mock' &&
                (ai.status === 'disabled' ||
                  ai.external_ai_enabled === false ||
                  ai.fallback_active === true ||
                  ai.provider_mode === 'fallback' ||
                  ai.provider_mode === 'deterministic_only');
              return (
                <StatusDot
                  label="AI"
                  status={ai?.status}
                  mode={ai?.mode}
                  badgeOverride={aiFallback ? 'FALLBACK' : undefined}
                  toneOverride={aiFallback ? 'warn' : undefined}
                />
              );
            })()}
            <StatusDot
              label="Engine"
              status={status?.validation_engine.status}
              mode={status?.validation_engine.mode}
            />
            <div className="hidden items-center gap-1.5 rounded-md border border-border bg-elevated px-2.5 py-1 text-xs text-ink-muted sm:flex">
              <Activity className="h-3.5 w-3.5 text-pass" />
              <span className="font-mono text-[10px]">C++17</span>
            </div>
            {authUser?.authenticated ? (
              <div className="flex items-center gap-1.5 rounded-md border border-border bg-elevated px-2.5 py-1 text-xs text-ink">
                <User className="h-3.5 w-3.5 text-engine" />
                <span className="max-w-[110px] truncate text-[11px]">{authUser.display_name || authUser.email}</span>
                <button
                  type="button"
                  onClick={handleLogout}
                  title="Sign out"
                  className="ml-1 text-ink-muted hover:text-fail"
                >
                  <LogOut className="h-3.5 w-3.5" />
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setAuthError(null);
                  setAuthMode('login');
                  setAuthModalOpen(true);
                }}
                className="inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-elevated px-2.5 py-1 text-xs font-medium text-ink hover:bg-border"
              >
                <LogIn className="h-3.5 w-3.5 text-engine" />
                <span>Sign In</span>
              </button>
            )}
          </div>
        </header>

        {/* Mobile quick nav */}
        <nav className="flex gap-1 overflow-x-auto border-b border-border bg-surface px-3 py-2 lg:hidden">
          {NAV_ITEMS.map(({ to, label }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                `shrink-0 rounded-md px-2.5 py-1 text-xs font-medium ${
                  isActive ? 'bg-elevated text-ink' : 'text-ink-muted'
                }`
              }
            >
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="border-b border-border/60 bg-surface/60 px-4 py-1.5 text-[11px] text-ink-subtle lg:px-6">
          {authUser?.authenticated
            ? `Signed in as ${authUser.email} — submissions, history, and Mistake Memory are scoped to your account.`
            : 'Anonymous demo session (server-isolated cookie). Sign in to keep your own persistent account history; avoid pasting private code in anonymous mode.'}
        </div>

        <main className="flex-1 p-4 lg:p-6">{children}</main>
      </div>

      {authModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-sm rounded-lg border border-border-strong bg-surface p-5 shadow-xl">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-ink">
                {authMode === 'login' ? 'Sign in to CodeDNA' : 'Create CodeDNA Account'}
              </h2>
              <button
                type="button"
                onClick={() => setAuthModalOpen(false)}
                className="text-xs text-ink-muted hover:text-ink"
              >
                Close
              </button>
            </div>
            <form onSubmit={handleAuthSubmit} className="mt-4 space-y-3">
              {authMode === 'register' && (
                <label className="block text-xs text-ink-muted">
                  Display Name
                  <input
                    type="text"
                    required
                    minLength={2}
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    className="mt-1 w-full rounded border border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                  />
                </label>
              )}
              <label className="block text-xs text-ink-muted">
                Email
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="mt-1 w-full rounded border border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                />
              </label>
              <label className="block text-xs text-ink-muted">
                Password {authMode === 'register' ? '(min 8 chars)' : ''}
                <input
                  type="password"
                  required
                  minLength={authMode === 'register' ? 8 : 1}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="mt-1 w-full rounded border border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                />
              </label>
              {authError && <p className="text-xs text-fail">{authError}</p>}
              <button
                type="submit"
                disabled={authBusy}
                className="w-full rounded-md bg-engine px-3 py-2 text-xs font-semibold text-canvas hover:bg-engine/90 disabled:opacity-50"
              >
                {authBusy ? 'Please wait...' : authMode === 'login' ? 'Sign In' : 'Create Account'}
              </button>
            </form>
            <div className="mt-3 text-center text-xs text-ink-muted">
              {authMode === 'login' ? (
                <button type="button" onClick={() => setAuthMode('register')} className="text-engine hover:underline">
                  Need an account? Register
                </button>
              ) : (
                <button type="button" onClick={() => setAuthMode('login')} className="text-engine hover:underline">
                  Already have an account? Sign in
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
