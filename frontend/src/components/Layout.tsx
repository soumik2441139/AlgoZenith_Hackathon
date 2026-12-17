import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Eye, EyeOff, LogIn, LogOut, User } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { CommandPalette } from './layout/CommandPalette';
import { OtpCodeInput } from './auth/OtpCodeInput';
import { saveOtpChallengeMeta } from '../pages/VerifyOtpPage';

const NAV_ITEMS = [
  { to: '/', label: '01. OVERVIEW', ariaLabel: 'Overview' },
  { to: '/workspace', label: '02. WORKSPACE', ariaLabel: 'Programmer Workspace' },
  { to: '/validation', label: '03. VALIDATION', ariaLabel: 'Validation Investigation' },
  { to: '/problem-setter', label: '04. MUTATION LAB', ariaLabel: 'Problem Setter' },
  { to: '/mistakes', label: '05. MISTAKE GRAPH', ariaLabel: 'Mistake Memory' },
  { to: '/history', label: '06. HISTORY', ariaLabel: 'Validation History' },
  { to: '/settings', label: '07. SETTINGS', ariaLabel: 'Settings & Status' },
];

const HEADER_TITLES: Record<string, string> = {
  '/': 'COMMAND CENTER // TELEMETRY',
  '/workspace': 'PROGRAMMER WORKSPACE // C++17',
  '/validation': 'VALIDATION // INVESTIGATION',
  '/problem-setter': 'MUTATION LAB // ADVERSARIAL SUITE',
  '/mistakes': 'MISTAKE MEMORY // KNOWLEDGE GRAPH',
  '/history': 'VALIDATION HISTORY // AUDIT LOG',
  '/settings': 'SETTINGS // SERVICE TELEMETRY',
  '/verify-email': 'AUTH // EMAIL OTP VERIFICATION',
};

export function Layout({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const { data: status } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
    refetchInterval: 15000,
    retry: 1,
  });
  const { data: authUser, isFetched: authFetched } = useQuery({
    queryKey: ['auth-me'],
    queryFn: api.authMe,
    retry: false,
  });

  const [isDark, setIsDark] = useState<boolean>(() =>
    typeof document !== 'undefined'
      ? document.documentElement.classList.contains('dark')
      : true
  );
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authMode, setAuthMode] = useState<'login' | 'register' | 'forgot' | 'reset_otp' | 'reset_pw'>('login');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [resetChallengeId, setResetChallengeId] = useState('');
  const [resetOtp, setResetOtp] = useState('');
  const [resetToken, setResetToken] = useState('');
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const toggleTheme = () => {
    const nextDark = !document.documentElement.classList.contains('dark');
    if (nextDark) document.documentElement.classList.add('dark');
    else document.documentElement.classList.remove('dark');
    try {
      localStorage.setItem('codedna-theme', nextDark ? 'dark' : 'light');
    } catch {
      // ignore storage errors
    }
    setIsDark(nextDark);
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
      } else if (e.key === 'Escape' && authModalOpen) {
        setAuthModalOpen(false);
        setPassword('');
        setResetOtp('');
        setResetToken('');
        setResetChallengeId('');
        setShowPassword(false);
        setAuthError(null);
        setAuthNotice(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [authModalOpen]);

  // Auth-aware Landing Page entry gate: open Sign In if unauthenticated, or go straight to Overview/target if already signed in
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (params.get('auth') !== 'signin' || !authFetched) return;
    if (!authUser?.authenticated) {
      setAuthError(null);
      setAuthNotice(null);
      setAuthMode('login');
      setAuthModalOpen(true);
    }
    params.delete('auth');
    const cleanSearch = params.toString();
    navigate(
      { pathname: location.pathname, search: cleanSearch ? `?${cleanSearch}` : '' },
      { replace: true },
    );
  }, [location.pathname, location.search, authFetched, authUser?.authenticated, navigate]);

  const handleAuthSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setAuthNotice(null);
    setAuthBusy(true);
    try {
      if (authMode === 'register') {
        const res = await api.authRegister({ email, display_name: displayName, password });
        if (res.verification_required && res.verification_method === 'email_otp' && res.challenge_id) {
          const now = Date.now();
          const challengeState = {
            challengeId: res.challenge_id,
            emailMasked: res.email_masked || email,
            expiresAtMs: now + (res.expires_in || 300) * 1000,
            resendAvailableAtMs: now + (res.resend_available_in || 60) * 1000,
            deliveryStatus: res.email_delivery_status,
          };
          saveOtpChallengeMeta(challengeState);
          setAuthModalOpen(false);
          setPassword('');
          navigate('/verify-email', { state: challengeState });
          return;
        }
        if (res.verification_required && res.verification_method === 'email_link') {
          setPassword('');
          setAuthNotice(res.message || 'Account created. Check your email for your single-use verification link.');
          setAuthMode('login');
          return;
        }
      } else if (authMode === 'login') {
        await api.authLogin({ email, password });
        setAuthNotice(null);
      } else if (authMode === 'forgot') {
        const res = await api.authForgotPassword({ email });
        setResetChallengeId(res.challenge_id);
        setResetOtp('');
        setAuthNotice(res.message);
        setAuthMode('reset_otp');
        return;
      } else if (authMode === 'reset_otp') {
        const res = await api.authVerifyResetOtp({ challenge_id: resetChallengeId, otp: resetOtp });
        setResetToken(res.reset_token);
        setPassword('');
        setAuthNotice(res.message);
        setAuthMode('reset_pw');
        return;
      } else if (authMode === 'reset_pw') {
        const res = await api.authResetPassword({ reset_token: resetToken, new_password: password });
        setResetToken('');
        setResetOtp('');
        setPassword('');
        setAuthNotice(res.message);
        setAuthMode('login');
        return;
      }
      setAuthModalOpen(false);
      setPassword('');
      queryClient.invalidateQueries();
    } catch (err) {
      setAuthError(formatErrorForDisplay(err));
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

  // Full-bleed standalone views (Landing on /landing or codedna.in apex, & Credential Verification) render without workspace sidebar chrome
  const currentHost = typeof window !== 'undefined' ? window.location.hostname.toLowerCase() : '';
  const isApexLanding =
    location.pathname === '/' && (currentHost === 'codedna.in' || currentHost === 'www.codedna.in');
  if (location.pathname === '/landing' || location.pathname === '/verify-email' || isApexLanding) {
    return <>{children}</>;
  }

  const headerTitle = HEADER_TITLES[location.pathname] || 'CODEDNA.SYS // LAB';
  const engineStatus = status?.validation_engine.status;
  const engineOnline = engineStatus === 'ok';
  const enginePaused =
    engineStatus === 'paused' || Boolean(status?.validation_engine.emergency_stop);
  const engineHeaderLabel =
    status?.validation_engine.mode === 'mock'
      ? 'MOCK'
      : enginePaused
      ? 'PAUSED'
      : engineOnline
      ? 'READY'
      : engineStatus === 'starting'
      ? 'STARTING'
      : 'OFF';

  const aiDetails = status?.ai_service.details || {};
  const aiStatus = status?.ai_service.status;
  const aiExternalEnabled =
    status?.ai_service.external_ai_enabled ??
    (typeof aiDetails.external_ai_enabled === 'boolean' ? aiDetails.external_ai_enabled : undefined);
  const aiCredsConfigured =
    status?.ai_service.credentials_configured ??
    (typeof aiDetails.credentials_configured === 'boolean' ? aiDetails.credentials_configured : undefined);
  const aiIsFallback =
    (aiStatus === 'ok' || aiStatus === 'disabled') &&
    status?.ai_service.mode !== 'mock' &&
    (aiStatus === 'disabled' ||
      aiExternalEnabled === false ||
      status?.ai_service.fallback_active === true ||
      status?.ai_service.provider_mode === 'fallback' ||
      status?.ai_service.provider_mode === 'deterministic_only');
  const aiHeaderLabel =
    status?.ai_service.mode === 'mock'
      ? 'MOCK'
      : aiIsFallback
      ? 'FALLBACK'
      : aiStatus === 'ok' && aiExternalEnabled && aiCredsConfigured
      ? 'LIVE'
      : aiStatus === 'starting'
      ? 'STARTING'
      : 'OFF';
  const aiMode = aiHeaderLabel;

  return (
    <div className="flex min-h-screen bg-light-background text-light-on-background dark:bg-dark-background dark:text-dark-on-background font-mono">
      {/* 256px BRUTALIST SIDEBAR */}
      <aside className="sticky top-0 z-20 hidden h-screen w-64 shrink-0 flex-col justify-between border-r-2 border-light-outline bg-light-surface/90 backdrop-blur-[1px] dark:border-dark-outline dark:bg-dark-surface/90 lg:flex">
        <div>
          <div className="flex h-14 items-center gap-2 border-b-2 border-light-outline px-4 dark:border-dark-outline">
            <span className="inline-block h-3.5 w-3.5 border-2 border-light-outline bg-signal-orange dark:border-dark-outline" />
            <Link
              to="/landing"
              className="font-mono text-[15px] font-bold uppercase tracking-tight text-light-on-surface hover:text-signal-orange dark:text-dark-on-surface"
            >
              CODEDNA<span className="text-signal-orange">.SYS</span>
            </Link>
          </div>

          <nav className="space-y-1 p-3" aria-label="Main navigation">
            {NAV_ITEMS.map(({ to, label, ariaLabel }) => (
              <NavLink
                key={to}
                to={to}
                end={to === '/'}
                aria-label={ariaLabel}
                className={({ isActive }) =>
                  `ui-btn flex items-center justify-between px-3 py-2 font-mono text-xs uppercase tracking-wider ${
                    isActive
                      ? 'border-2 border-light-outline bg-light-primary text-light-on-primary font-semibold dark:border-dark-outline dark:bg-dark-primary dark:text-dark-on-primary'
                      : 'border-2 border-transparent text-light-on-surface-variant hover:border-light-outline hover:text-light-on-surface dark:text-dark-on-surface-variant dark:hover:border-dark-outline dark:hover:text-dark-on-surface'
                  }`
                }
              >
                {({ isActive }) => (
                  <>
                    <span>{label}</span>
                    {isActive && <span className="inline-block h-2 w-2 bg-signal-orange" />}
                  </>
                )}
              </NavLink>
            ))}
          </nav>
        </div>

        {/* Bottom Sandbox Engine Telemetry Box */}
        <div className="space-y-1.5 border-t-2 border-light-outline bg-light-surface-container-low p-3 dark:border-dark-outline dark:bg-dark-surface-container">
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-semibold uppercase tracking-wider">SANDBOX ENGINE</span>
            <span
              className={`font-bold uppercase ${
                engineOnline ? 'text-pass' : engineStatus === 'paused' ? 'text-warn' : 'text-fail'
              }`}
            >
              {engineOnline ? 'ONLINE' : (engineStatus || 'OFFLINE').toUpperCase()}
            </span>
          </div>
          <div className="flex items-center justify-between text-[11px] text-ink-muted">
            <span>AI SERVICE</span>
            <span className="uppercase">
              {status?.ai_service.mode === 'mock' ? 'MOCK' : aiMode}
            </span>
          </div>
          <div className="border-t border-border pt-1 text-[11px] text-ink-muted">
            g++ 13.2 // C++17
          </div>
        </div>
      </aside>

      {/* MAIN CONTENT WITH DOT-MATRIX GRID */}
      <div className="dot-grid-bg flex min-w-0 flex-1 flex-col">
        {/* STICKY TOPBAR (Desktop 56px + Stitch Mobile Topbar & Slide-Down Drawer) */}
        <header className="sticky top-0 z-30 border-b-2 border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface">
          {/* Mobile Stitch Topbar (< lg) */}
          <div className="flex h-14 items-center justify-between gap-2 px-4 lg:hidden">
            <Link to="/landing" className="flex shrink-0 items-center gap-1.5">
              <span className="inline-block h-3.5 w-3.5 border-2 border-light-outline bg-signal-orange dark:border-dark-outline" />
              <span className="font-mono text-sm font-bold uppercase tracking-tight">
                CODEDNA<span className="text-signal-orange">.SYS</span>
              </span>
            </Link>
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                onClick={() => setPaletteOpen(true)}
                aria-label="Open command palette"
                className="h-9 border-2 border-light-outline bg-light-surface-container-low px-2 font-mono text-[11px] font-semibold uppercase dark:border-dark-outline dark:bg-dark-background"
              >
                CMD+K
              </button>
              <button
                type="button"
                onClick={toggleTheme}
                aria-label="Toggle color theme"
                className="flex h-9 items-center gap-1 border-2 border-light-outline bg-light-surface px-2 font-mono text-[11px] font-semibold uppercase dark:border-dark-outline dark:bg-dark-surface"
              >
                <span className="inline-block h-2 w-2 bg-signal-orange" />
                <span>{isDark ? 'DARK' : 'LIGHT'}</span>
              </button>
              <button
                type="button"
                aria-label="Open navigation menu"
                aria-expanded={mobileMenuOpen}
                onClick={() => setMobileMenuOpen((v) => !v)}
                className="h-9 border-2 border-light-outline bg-light-primary px-2.5 font-mono text-[11px] font-bold uppercase text-light-on-primary dark:border-dark-outline dark:bg-dark-primary dark:text-dark-on-primary"
              >
                {mobileMenuOpen ? 'CLOSE' : 'MENU'}
              </button>
            </div>
          </div>

          {/* Mobile Stitch Slide-Down Console Drawer (< lg) */}
          {mobileMenuOpen && (
            <nav
              aria-label="Mobile navigation"
              className="divide-y divide-light-outline-variant border-t-2 border-light-outline bg-light-surface dark:divide-dark-outline-variant dark:border-dark-outline dark:bg-dark-surface lg:hidden"
            >
              {NAV_ITEMS.map(({ to, label, ariaLabel }) => (
                <NavLink
                  key={to}
                  to={to}
                  end={to === '/'}
                  aria-label={ariaLabel}
                  onClick={() => setMobileMenuOpen(false)}
                  className={({ isActive }) =>
                    `block px-4 py-3 font-mono text-xs font-semibold uppercase tracking-wider ${
                      isActive
                        ? 'bg-signal-orange text-on-signal-orange'
                        : 'text-light-on-surface hover:bg-light-surface-container dark:text-dark-on-surface dark:hover:bg-dark-surface-container'
                    }`
                  }
                >
                  {({ isActive }) => `${label}${isActive ? ' // ACTIVE' : ''}`}
                </NavLink>
              ))}
              <div className="flex items-center justify-between gap-2 bg-light-surface-container-low px-4 py-3 dark:bg-dark-surface-container">
                <div className="flex items-center gap-2 text-[11px] uppercase">
                  <span
                    className={`inline-block h-2 w-2 ${
                      engineOnline ? 'bg-pass' : enginePaused ? 'bg-warn' : 'bg-fail'
                    }`}
                  />
                  <span>ENGINE: {engineHeaderLabel}</span>
                </div>
                {authUser?.authenticated ? (
                  <button
                    type="button"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      handleLogout();
                    }}
                    className="border-2 border-light-outline bg-light-surface px-2.5 py-1 text-[11px] font-semibold uppercase text-fail dark:border-dark-outline dark:bg-dark-surface"
                  >
                    SIGN OUT
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      setAuthError(null);
                      setAuthNotice(null);
                      setAuthMode('login');
                      setAuthModalOpen(true);
                    }}
                    className="border-2 border-light-outline bg-signal-orange px-3 py-1 text-[11px] font-bold uppercase text-on-signal-orange dark:border-dark-outline"
                  >
                    SIGN IN
                  </button>
                )}
              </div>
            </nav>
          )}

          {/* Desktop 56px Topbar (lg+) */}
          <div className="hidden h-14 items-center justify-between gap-3 px-6 lg:flex">
          <div className="flex items-center gap-2.5">
            <span className="inline-block h-2 w-2 bg-signal-orange" />
            <h1 className="truncate font-mono text-xs font-semibold uppercase tracking-wider">
              {headerTitle}
            </h1>
          </div>

          <div className="flex items-center gap-2">
            <span className="hidden items-center gap-1.5 border-2 border-light-outline bg-light-surface-container-low px-2 py-1 font-mono text-[10px] font-semibold uppercase dark:border-dark-outline dark:bg-dark-surface-container xl:inline-flex">
              <span className="text-ink-muted">AI</span>
              <span
                className={
                  aiHeaderLabel === 'LIVE'
                    ? 'text-pass'
                    : aiHeaderLabel === 'FALLBACK' || aiHeaderLabel === 'MOCK'
                    ? 'text-warn'
                    : 'text-fail'
                }
              >
                {aiHeaderLabel}
              </span>
            </span>
            <span className="hidden items-center gap-1.5 border-2 border-light-outline bg-light-surface-container-low px-2 py-1 font-mono text-[10px] font-semibold uppercase dark:border-dark-outline dark:bg-dark-surface-container xl:inline-flex">
              <span className="text-ink-muted">ENGINE</span>
              <span
                className={
                  engineHeaderLabel === 'READY'
                    ? 'text-pass'
                    : engineHeaderLabel === 'PAUSED' || engineHeaderLabel === 'MOCK'
                    ? 'text-warn'
                    : 'text-fail'
                }
              >
                {engineHeaderLabel}
              </span>
            </span>

            <button
              type="button"
              onClick={() => setPaletteOpen(true)}
              className="hidden border-2 border-light-outline bg-light-surface-container-low px-2.5 py-1 font-mono text-[11px] font-semibold uppercase hover:border-signal-orange dark:border-dark-outline dark:bg-dark-surface-container md:inline-block"
            >
              CMD + K
            </button>

            <button
              type="button"
              onClick={toggleTheme}
              aria-label="Toggle Light and Dark Mode"
              className="flex items-center gap-1.5 border-2 border-light-outline bg-light-surface px-2.5 py-1 font-mono text-[11px] font-semibold uppercase hover:bg-light-surface-container dark:border-dark-outline dark:bg-dark-surface dark:hover:bg-dark-surface-container"
            >
              <span className="inline-block h-2 w-2 bg-signal-orange" />
              <span>{isDark ? 'DARK' : 'LIGHT'}</span>
            </button>

            <Link
              to="/workspace"
              className="split-cap-btn hidden items-stretch border-2 border-light-outline font-mono text-[11px] font-semibold uppercase dark:border-dark-outline sm:inline-flex"
            >
              <span className="flex w-7 items-center justify-center border-r-2 border-light-outline bg-signal-orange font-bold text-on-signal-orange dark:border-dark-outline">
                <span className="cap-arrow inline-block">→</span>
              </span>
              <span className="flex items-center bg-light-primary px-2.5 py-1 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                NEW CHALLENGE
              </span>
            </Link>

            {authUser?.authenticated ? (
              <div className="flex items-center gap-1.5 border-2 border-light-outline bg-light-surface-container-low px-2.5 py-1 text-[11px] dark:border-dark-outline dark:bg-dark-surface-container">
                <User className="h-3.5 w-3.5 text-signal-orange" />
                <span className="hidden max-w-[96px] truncate sm:inline">
                  {authUser.display_name || authUser.email}
                </span>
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
                className="inline-flex items-center gap-1.5 border-2 border-light-outline bg-light-surface-container-low px-2.5 py-1 text-[11px] font-semibold uppercase hover:border-signal-orange dark:border-dark-outline dark:bg-dark-surface-container"
              >
                <LogIn className="h-3.5 w-3.5 text-signal-orange" />
                <span>SIGN IN</span>
              </button>
            )}
          </div>
          </div>
        </header>

        <div className="relative z-20 border-b border-border bg-surface-subtle/90 px-4 py-1 text-[11px] text-ink-muted backdrop-blur-[1px] lg:px-6">
          {authUser?.authenticated
            ? `Signed in as ${authUser.email} — account-scoped history & mistake memory`
            : 'Anonymous demo session (cookie-isolated) — sign in for persistent account history'}
        </div>

        <main className="flex-1 p-4 lg:p-6">{children}</main>
      </div>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />

      {authModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="w-full max-w-sm border-2 border-light-outline bg-light-surface p-5 dark:border-dark-outline dark:bg-dark-surface">
            <div className="flex items-center justify-between border-b-2 border-light-outline pb-3 dark:border-dark-outline">
              <h2 className="font-mono text-xs font-bold uppercase tracking-wider">
                {authMode === 'login'
                  ? '// SIGN IN TO CODEDNA'
                  : authMode === 'register'
                  ? '// CREATE CODEDNA ACCOUNT'
                  : authMode === 'forgot'
                  ? '// RECOVER PASSWORD'
                  : authMode === 'reset_otp'
                  ? '// VERIFY RESET CODE'
                  : '// SET NEW PASSWORD'}
              </h2>
              <button
                type="button"
                onClick={() => {
                  setAuthModalOpen(false);
                  setPassword('');
                  setResetOtp('');
                  setResetToken('');
                  setResetChallengeId('');
                  setShowPassword(false);
                  setAuthError(null);
                  setAuthNotice(null);
                }}
                className="font-mono text-xs uppercase text-ink-muted hover:text-signal-orange"
              >
                ESC
              </button>
            </div>
            <form onSubmit={handleAuthSubmit} className="mt-4 space-y-3">
              {authMode === 'register' && (
                <label className="block text-[11px] uppercase text-ink-muted">
                  Display Name
                  <input
                    type="text"
                    required
                    minLength={2}
                    autoComplete="name"
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    className="mt-1 w-full border-2 border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                  />
                </label>
              )}
              {(authMode === 'login' || authMode === 'register' || authMode === 'forgot') && (
                <label className="block text-[11px] uppercase text-ink-muted">
                  Email
                  <input
                    type="email"
                    required
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    className="mt-1 w-full border-2 border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                  />
                </label>
              )}
              {authMode === 'reset_otp' && (
                <OtpCodeInput
                  value={resetOtp}
                  onChange={setResetOtp}
                  disabled={authBusy}
                  hasError={Boolean(authError)}
                  label="6-digit password reset code"
                />
              )}
              {(authMode === 'login' || authMode === 'register' || authMode === 'reset_pw') && (
                <label className="block text-[11px] uppercase text-ink-muted">
                  {authMode === 'reset_pw' ? 'New Password (min 8 chars)' : `Password ${authMode === 'register' ? '(min 8 chars)' : ''}`}
                  <div className="relative mt-1">
                    <input
                      type={showPassword ? 'text' : 'password'}
                      required
                      minLength={authMode === 'register' || authMode === 'reset_pw' ? 8 : 1}
                      autoComplete={authMode === 'login' ? 'current-password' : 'new-password'}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      className="w-full border-2 border-border-strong bg-canvas py-1.5 pl-2.5 pr-9 text-xs text-ink"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((prev) => !prev)}
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                      className="absolute right-2 top-1/2 -translate-y-1/2 text-ink-muted hover:text-signal-orange"
                    >
                      {showPassword ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                    </button>
                  </div>
                  {(authMode === 'register' || authMode === 'reset_pw') && password.length > 0 && (
                    <div className="mt-1.5 flex items-center justify-between text-[10px] normal-case">
                      <span
                        className={
                          password.length >= 12 && /[A-Z]/.test(password) && /\d/.test(password)
                            ? 'text-pass'
                            : password.length >= 8
                              ? 'text-signal-orange'
                              : 'text-fail'
                        }
                      >
                        {password.length < 8
                          ? `Need ${8 - password.length} more characters`
                          : password.length >= 12 && /[A-Z]/.test(password) && /\d/.test(password)
                            ? 'Strong password'
                            : 'Acceptable — add uppercase & digits for stronger security'}
                      </span>
                    </div>
                  )}
                </label>
              )}
              {authNotice && <p className="text-xs text-pass">{authNotice}</p>}
              {authError && <p className="text-xs text-fail">{authError}</p>}
              <button
                type="submit"
                disabled={authBusy || (authMode === 'reset_otp' && resetOtp.length !== 6)}
                className="split-cap-btn flex w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline disabled:opacity-50"
              >
                <span
                  aria-hidden="true"
                  className="flex w-9 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline"
                >
                  →
                </span>
                <span className="flex flex-1 items-center justify-center bg-light-primary py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                  {authBusy
                    ? 'Processing...'
                    : authMode === 'login'
                    ? 'Sign In'
                    : authMode === 'register'
                    ? 'Create Account'
                    : authMode === 'forgot'
                    ? 'Send Reset Code'
                    : authMode === 'reset_otp'
                    ? 'Verify Reset Code'
                    : 'Update Password'}
                </span>
              </button>
            </form>
            <div className="mt-3 flex flex-col items-center gap-1.5 text-center text-[11px] text-ink-muted">
              {authMode === 'login' ? (
                <>
                  <button
                    type="button"
                    onClick={() => {
                      setAuthError(null);
                      setAuthNotice(null);
                      setAuthMode('register');
                    }}
                    className="uppercase text-signal-orange hover:underline"
                  >
                    Need an account? Register
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setAuthError(null);
                      setAuthNotice(null);
                      setAuthMode('forgot');
                    }}
                    className="uppercase text-ink-muted hover:text-ink hover:underline"
                  >
                    Forgot password?
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setAuthError(null);
                    setAuthNotice(null);
                    setAuthMode('login');
                  }}
                  className="uppercase text-signal-orange hover:underline"
                >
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
