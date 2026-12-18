import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { LogIn, LogOut, User } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { CommandPalette } from './layout/CommandPalette';
import { saveOtpChallengeMeta } from '../pages/VerifyOtpPage';
import { AuthGateScreen, type AuthMode } from './auth/AuthGateScreen';
import {
  clearProfileOverviewTransition,
  pendingProfileOverviewTransition,
  PROFILE_TRANSITION_EVENT,
  ProfileToOverviewTransition,
  queueProfileOverviewTransition,
  type ProfileTransitionPayload,
} from './preloaders/ProfileToOverviewTransition';
import { safeNextPath } from '../auth/safeNext';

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
  const [transitionPayload, setTransitionPayload] = useState<ProfileTransitionPayload | null>(null);
  const transitionFinishing = useRef(false);

  const { data: authUser, isFetched: authFetched } = useQuery({
    queryKey: ['auth-me'],
    queryFn: async () => {
      try {
        return await api.authMe();
      } catch {
        // A revoked session or unavailable auth service must never preserve cached access.
        return { authenticated: false, is_anonymous: false, user_id: null, email: null, display_name: null };
      }
    },
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchOnMount: 'always',
    refetchInterval: 60_000,
  });
  const { data: status } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
    enabled: Boolean(authUser?.authenticated),
    refetchInterval: 15000,
    retry: 1,
  });

  const host = typeof window !== 'undefined' ? window.location.hostname.toLowerCase() : '';
  const isApexLanding = location.pathname === '/' && (host === 'codedna.in' || host === 'www.codedna.in');
  const isPublicStatus = location.pathname === '/' && host === 'status.codedna.in';
  const isLocalDemo = (host === 'localhost' || host === '127.0.0.1') &&
    import.meta.env.VITE_ALLOW_ANONYMOUS_DEMO === 'true';
  const isAuthRoute = ['/login', '/register', '/forgot-password'].includes(location.pathname);
  const isPublicRoute = location.pathname === '/landing' || location.pathname === '/verify-email' ||
    isApexLanding || isPublicStatus;
  const requestedNext = safeNextPath(new URLSearchParams(location.search).get('next'));

  useEffect(() => {
    const recheck = () => { void queryClient.invalidateQueries({ queryKey: ['auth-me'] }); };
    window.addEventListener('codedna:auth-invalid', recheck);
    return () => window.removeEventListener('codedna:auth-invalid', recheck);
  }, [queryClient]);

  useEffect(() => {
    const onQueued = (event: Event) => {
      setTransitionPayload((event as CustomEvent<ProfileTransitionPayload>).detail);
    };
    window.addEventListener(PROFILE_TRANSITION_EVENT, onQueued);
    return () => window.removeEventListener(PROFILE_TRANSITION_EVENT, onQueued);
  }, []);

  const finishTransition = useCallback(async () => {
    if (transitionFinishing.current) return;
    transitionFinishing.current = true;
    try {
      // Skip and timer completion both require a fresh, authoritative session check.
      const verified = await api.authMe();
      if (!verified.authenticated) throw new Error('Session is no longer authenticated');
      queryClient.setQueryData(['auth-me'], verified);
    } catch {
      queryClient.setQueryData(['auth-me'], {
        authenticated: false, is_anonymous: false, user_id: null, email: null, display_name: null,
      });
    } finally {
      clearProfileOverviewTransition();
      setTransitionPayload(null);
      transitionFinishing.current = false;
    }
  }, [queryClient]);

  useEffect(() => {
    if (authFetched && !authUser?.authenticated && !isLocalDemo) {
      queryClient.removeQueries({ predicate: (q) => !['auth-me', 'public-health'].includes(String(q.queryKey[0])) });
    }
  }, [authFetched, authUser?.authenticated, isLocalDemo, queryClient]);

  useEffect(() => {
    if (location.pathname === '/register') setAuthMode('register');
    else if (location.pathname === '/login') setAuthMode('login');
    else if (location.pathname === '/forgot-password') setAuthMode('forgot');
  }, [location.pathname]);

  useEffect(() => {
    if (!authFetched) return;
    if (isAuthRoute) {
      if (authUser?.authenticated) navigate(requestedNext, { replace: true });
      return;
    }
    if (!isPublicRoute && !isLocalDemo && !authUser?.authenticated) {
      const params = new URLSearchParams(location.search);
      params.delete('auth');
      const search = params.toString();
      const target = safeNextPath(`${location.pathname}${search ? `?${search}` : ''}`);
      navigate(`/login?next=${encodeURIComponent(target)}`, { replace: true });
    }
  }, [authFetched, authUser?.authenticated, isAuthRoute, isPublicRoute, isLocalDemo,
      location.pathname, location.search, navigate, requestedNext]);

  const setGateMode = (mode: AuthMode) => {
    setAuthMode(mode);
    if (isAuthRoute && (mode === 'login' || mode === 'register' || mode === 'forgot')) {
      const path = mode === 'forgot' ? '/forgot-password' : `/${mode}`;
      navigate(`${path}?next=${encodeURIComponent(requestedNext)}`);
    }
  };

  const [isDark, setIsDark] = useState<boolean>(() =>
    typeof document !== 'undefined'
      ? document.documentElement.classList.contains('dark')
      : true
  );
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authMode, setAuthMode] = useState<AuthMode>('login');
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
          navigate(`/verify-email?next=${encodeURIComponent(requestedNext)}`, { state: challengeState });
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
      if (authMode === 'login' || authMode === 'register') {
        queueProfileOverviewTransition(displayName || email);
      }
      await queryClient.invalidateQueries({ queryKey: ['auth-me'] });
      if (isAuthRoute && (authMode === 'login' || authMode === 'register')) {
        navigate(requestedNext, { replace: true });
      }
    } catch (err) {
      setAuthError(formatErrorForDisplay(err));
    } finally {
      setAuthBusy(false);
    }
  };

  const handleLogout = async () => {
    try {
      await api.authLogout();
      queryClient.setQueryData(['auth-me'], {
        authenticated: false,
        is_anonymous: false,
        user_id: null,
        email: null,
        display_name: null,
      });
      queryClient.removeQueries({ predicate: (q) => !['auth-me', 'public-health'].includes(String(q.queryKey[0])) });
      navigate('/login?next=%2F', { replace: true });
    } catch (err) {
      setAuthError(formatErrorForDisplay(err));
      await queryClient.invalidateQueries({ queryKey: ['auth-me'] });
    }
  };

  // Full-bleed standalone views (Landing on /landing or codedna.in apex, Credential Verification, and public status.codedna.in) render without workspace sidebar chrome
  if (isPublicRoute) {
    return <>{children}</>;
  }

  // Strict production authentication gate:
  // On non-localhost hosts (e.g. app.codedna.in), NO unauthenticated user can ever see
  // Overview, Workspace, Problem Setter, Mistake Memory, History, Settings, or sidebar tabs.
  // They see ONLY the full-screen Stitch Auth Gate (Sign In / Register -> OTP Verification).
  const requireStrictAuthGate = !isLocalDemo || isAuthRoute;

  if (requireStrictAuthGate) {
    if (!authFetched) {
      return (
        <div className="dot-grid-bg flex min-h-screen flex-col items-center justify-center bg-canvas p-6 font-mono text-ink antialiased">
          <div className="w-full max-w-sm border-2 border-light-outline bg-surface p-6 text-center dark:border-dark-outline">
            <div className="mb-2 inline-flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-signal-orange">
              <span className="inline-block h-2 w-2 animate-pulse bg-signal-orange" />
              AUTH // VERIFYING SESSION
            </div>
            <p className="text-xs text-ink-muted">Checking authenticated session state...</p>
          </div>
        </div>
      );
    }

    if (!authUser?.authenticated) {
      return (
        <AuthGateScreen
          fullScreen
          authMode={authMode}
          setAuthMode={setGateMode}
          email={email}
          setEmail={setEmail}
          displayName={displayName}
          setDisplayName={setDisplayName}
          password={password}
          setPassword={setPassword}
          showPassword={showPassword}
          setShowPassword={setShowPassword}
          resetOtp={resetOtp}
          setResetOtp={setResetOtp}
          authNotice={authNotice}
          authError={authError}
          authBusy={authBusy}
          isDark={isDark}
          toggleTheme={toggleTheme}
          onSubmit={handleAuthSubmit}
          onResetErrors={() => {
            setAuthError(null);
            setAuthNotice(null);
          }}
        />
      );
    }
  }

  // This branch is outside the product shell. No header, sidebar, or route component mounts.
  const pendingTransition = authUser?.authenticated
    ? transitionPayload ?? pendingProfileOverviewTransition()
    : null;
  if (pendingTransition) {
    return (
      <ProfileToOverviewTransition
        operatorHandle={pendingTransition.operatorHandle}
        onComplete={finishTransition}
      />
    );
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
        <AuthGateScreen
          fullScreen={false}
          authMode={authMode}
          setAuthMode={setAuthMode}
          email={email}
          setEmail={setEmail}
          displayName={displayName}
          setDisplayName={setDisplayName}
          password={password}
          setPassword={setPassword}
          showPassword={showPassword}
          setShowPassword={setShowPassword}
          resetOtp={resetOtp}
          setResetOtp={setResetOtp}
          authNotice={authNotice}
          authError={authError}
          authBusy={authBusy}
          isDark={isDark}
          toggleTheme={toggleTheme}
          onSubmit={handleAuthSubmit}
          onResetErrors={() => {
            setAuthError(null);
            setAuthNotice(null);
          }}
          onCloseModal={() => {
            setAuthModalOpen(false);
            setPassword('');
            setResetOtp('');
            setResetToken('');
            setResetChallengeId('');
            setShowPassword(false);
            setAuthError(null);
            setAuthNotice(null);
          }}
        />
      )}
    </div>
  );
}
