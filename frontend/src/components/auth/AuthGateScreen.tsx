import type { FormEvent } from 'react';
import { Eye, EyeOff, ShieldCheck } from 'lucide-react';
import { OtpCodeInput } from './OtpCodeInput';
import { AuthSecurityBackdrop } from './AuthSecurityBackdrop';

export type AuthMode = 'login' | 'register' | 'forgot' | 'reset_otp' | 'reset_pw';

interface AuthGateScreenProps {
  authMode: AuthMode;
  setAuthMode: (mode: AuthMode) => void;
  email: string;
  setEmail: (val: string) => void;
  displayName: string;
  setDisplayName: (val: string) => void;
  password: string;
  setPassword: (val: string) => void;
  showPassword: boolean;
  setShowPassword: (val: boolean) => void;
  resetOtp: string;
  setResetOtp: (val: string) => void;
  authNotice: string | null;
  authError: string | null;
  authBusy: boolean;
  isDark: boolean;
  toggleTheme: () => void;
  onSubmit: (e: FormEvent) => void;
  onResetErrors: () => void;
  /** True when rendered as a full-screen unauthenticated gate (no dashboard behind it). */
  fullScreen: boolean;
  /** Only used when fullScreen=false (local demo modal). */
  onCloseModal?: () => void;
}

/**
 * Google Stitch "CodeDNA — Sign In" & "Credential Verification" brutalist auth surface.
 *
 * In fullScreen mode (production unauthenticated gate), renders on the full-viewport
 * `dot-grid-bg` canvas with ZERO dashboard, sidebar, or tabs behind it, and NO dismiss button
 * into the app — unauthenticated visitors can only sign in, register (with 06-key OTP),
 * recover password, or return to the public Landing Page.
 */
export function AuthGateScreen({
  authMode,
  setAuthMode,
  email,
  setEmail,
  displayName,
  setDisplayName,
  password,
  setPassword,
  showPassword,
  setShowPassword,
  resetOtp,
  setResetOtp,
  authNotice,
  authError,
  authBusy,
  isDark,
  toggleTheme,
  onSubmit,
  onResetErrors,
  fullScreen,
  onCloseModal,
}: AuthGateScreenProps) {
  const host = typeof window !== 'undefined' ? window.location.hostname.toLowerCase() : '';
  const landingHref =
    host === 'app.codedna.in' || host.endsWith('.codedna.in')
      ? 'https://codedna.in/'
      : '/landing';

  const headingText =
    authMode === 'login'
      ? 'SIGN IN TO CODEDNA'
      : authMode === 'register'
        ? 'REGISTER FOR CODEDNA'
        : authMode === 'forgot'
          ? 'RECOVER PASSWORD'
          : authMode === 'reset_otp'
            ? 'VERIFY RESET CODE'
            : 'SET NEW PASSWORD';

  const switchMode = (next: AuthMode) => {
    onResetErrors();
    setPassword('');
    setShowPassword(false);
    setAuthMode(next);
  };

  const card = (
    <section className="cdna-glass-card relative w-full max-w-md overflow-hidden">
      {/* Stitch #37 Corner Reticles */}
      <span className="pointer-events-none absolute left-2 top-2 z-20 h-2.5 w-2.5 border-l-2 border-t-2 border-signal-orange" />
      <span className="pointer-events-none absolute right-2 top-2 z-20 h-2.5 w-2.5 border-r-2 border-t-2 border-light-outline/40 dark:border-light-background/50" />
      <span className="pointer-events-none absolute bottom-2 left-2 z-20 h-2.5 w-2.5 border-b-2 border-l-2 border-light-outline/40 dark:border-light-background/50" />
      <span className="pointer-events-none absolute bottom-2 right-2 z-20 h-2.5 w-2.5 border-b-2 border-r-2 border-signal-orange" />
      {/* Card Header Strip (Stitch AUTH // SESSION GATE) */}
      <div className="flex items-center justify-between border-b-2 border-light-outline bg-light-surface-container-low px-4 py-2.5 dark:border-dark-outline dark:bg-dark-surface-container">
        <div className="flex items-center gap-2">
          <span
            className={`inline-block h-2 w-2 ${
              authError ? 'bg-fail' : authNotice ? 'bg-pass' : 'bg-signal-orange'
            }`}
          />
          <span className="font-mono text-xs font-semibold uppercase tracking-wider">
            {authMode === 'register'
              ? 'AUTH // 06-KEY REGISTRATION'
              : authMode === 'reset_otp' || authMode === 'forgot' || authMode === 'reset_pw'
                ? 'AUTH // PASSWORD RECOVERY'
                : 'AUTH // SESSION GATE'}
          </span>
        </div>
        {fullScreen ? (
          <a
            href={landingHref}
            className="font-mono text-xs uppercase text-ink-muted transition-colors hover:text-signal-orange"
          >
            ← LANDING
          </a>
        ) : (
          <button
            type="button"
            onClick={onCloseModal}
            className="font-mono text-xs uppercase text-ink-muted hover:text-signal-orange"
          >
            ESC
          </button>
        )}
      </div>

      {/* Form Body */}
      <form onSubmit={onSubmit} className="flex flex-col gap-4 p-5 sm:p-6">
        <div className="border-b-2 border-light-outline pb-3 dark:border-dark-outline">
          <h1 className="font-mono text-lg font-bold uppercase tracking-tight sm:text-xl">
            <span className="text-signal-orange">//</span> {headingText}
          </h1>
          <p className="mt-1 text-[11px] leading-relaxed text-ink-muted">
            {authMode === 'login'
              ? 'Authenticate to unlock Overview, Programmer Workspace, Mutation Lab, and Mistake Memory.'
              : authMode === 'register'
                ? 'Create your CodeDNA developer account. Email OTP verification is required before workspace access.'
                : authMode === 'forgot'
                  ? 'Enter your account email to request a 6-digit password recovery code.'
                  : authMode === 'reset_otp'
                    ? 'Enter the 6-digit reset code sent to your email.'
                    : 'Choose a new password (min 8 characters). All prior sessions will be revoked.'}
          </p>
        </div>

        {/* Explicit OTP Verification Notice on Register */}
        {authMode === 'register' && (
          <div className="flex items-start gap-2.5 border-2 border-signal-orange/70 bg-signal-orange/10 px-3 py-2.5 text-[11px]">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-signal-orange" />
            <div className="space-y-0.5">
              <div className="font-mono font-bold uppercase tracking-wider text-signal-orange">
                06-KEY EMAIL OTP VERIFICATION REQUIRED
              </div>
              <p className="leading-relaxed text-ink">
                After clicking <strong>Create Account</strong>, we will email a 6-digit OTP code
                and redirect you directly to the <strong>Credential Verification</strong> screen to
                activate your account.
              </p>
            </div>
          </div>
        )}

        <div className="flex flex-col gap-3">
          {authMode === 'register' && (
            <label className="block font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
              Display Name
              <input
                type="text"
                required
                minLength={2}
                autoComplete="name"
                placeholder="operator_01"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                className="mt-1.5 h-11 w-full border-2 border-light-outline bg-light-surface-container-low px-3 font-mono text-xs text-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-signal-orange dark:border-dark-outline dark:bg-dark-background"
              />
            </label>
          )}

          {(authMode === 'login' || authMode === 'register' || authMode === 'forgot') && (
            <label className="block font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
              Email
              <input
                type="email"
                required
                autoComplete="email"
                placeholder="operator@codedna.in"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="mt-1.5 h-11 w-full border-2 border-light-outline bg-light-surface-container-low px-3 font-mono text-xs text-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-signal-orange dark:border-dark-outline dark:bg-dark-background"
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
            <div className="block font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
              <div className="flex items-center justify-between">
                <label htmlFor="auth-password-input">
                  {authMode === 'reset_pw'
                    ? 'New Password (min 8 chars)'
                    : `Password ${authMode === 'register' ? '(min 8 chars)' : ''}`}
                </label>
                <button
                  type="button"
                  onClick={() => setShowPassword(!showPassword)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  className="inline-flex items-center gap-1 font-mono text-[11px] uppercase text-ink-muted hover:text-signal-orange"
                >
                  {showPassword ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                  <span>{showPassword ? 'HIDE' : 'SHOW'}</span>
                </button>
              </div>
              <input
                id="auth-password-input"
                type={showPassword ? 'text' : 'password'}
                required
                minLength={authMode === 'register' || authMode === 'reset_pw' ? 8 : 1}
                autoComplete={authMode === 'login' ? 'current-password' : 'new-password'}
                placeholder="••••••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="mt-1.5 h-11 w-full border-2 border-light-outline bg-light-surface-container-low px-3 font-mono text-xs text-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-signal-orange dark:border-dark-outline dark:bg-dark-background"
              />
              {(authMode === 'register' || authMode === 'reset_pw') && password.length > 0 && (
                <div className="mt-1.5 text-[10px] normal-case">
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
            </div>
          )}
        </div>

        {authNotice && (
          <div
            role="status"
            className="border-2 border-pass bg-pass/10 px-3 py-2 text-xs text-pass"
          >
            {authNotice}
          </div>
        )}

        {authError && (
          <div
            role="alert"
            className="border-2 border-fail bg-fail/10 px-3 py-2 text-xs text-fail"
          >
            {authError}
          </div>
        )}

        {/* Primary Split-Cap Action Button (Stitch) */}
        <button
          type="submit"
          disabled={authBusy || (authMode === 'reset_otp' && resetOtp.length !== 6)}
          className="split-cap-btn inline-flex h-12 w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase tracking-wider dark:border-dark-outline disabled:opacity-50"
        >
          <span
            aria-hidden="true"
            className="flex w-12 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-base font-bold text-on-signal-orange dark:border-dark-outline"
          >
            →
          </span>
          <span className="flex flex-1 items-center justify-center bg-light-primary px-4 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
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

        {/* Mode Switch Links */}
        <div className="flex flex-col items-center gap-2 pt-1 text-center font-mono text-xs">
          {authMode === 'login' ? (
            <>
              <button
                type="button"
                onClick={() => switchMode('register')}
                className="uppercase text-signal-orange hover:underline"
              >
                Need an account? Register
              </button>
              <button
                type="button"
                onClick={() => switchMode('forgot')}
                className="uppercase text-ink-muted hover:text-ink hover:underline"
              >
                Forgot password?
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => switchMode('login')}
              className="uppercase text-signal-orange hover:underline"
            >
              Already have an account? Sign in
            </button>
          )}
        </div>
      </form>
    </section>
  );

  if (!fullScreen) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-[2px]">
        {card}
      </div>
    );
  }

  return (
    <div className="relative flex min-h-screen flex-col overflow-x-hidden bg-canvas font-mono text-ink antialiased">
      <AuthSecurityBackdrop />

      {/* Top Bar matching Stitch Sign In & Credential Verification Mono */}
      <header className="relative z-10 flex h-14 items-center justify-between gap-3 border-b-2 border-light-outline bg-surface/90 px-4 backdrop-blur-md sm:px-6 dark:border-dark-outline">
        <div className="flex items-center gap-3">
          <a href={landingHref} className="flex items-center gap-2">
            <span className="inline-block h-3.5 w-3.5 border-2 border-light-outline bg-signal-orange dark:border-dark-outline" />
            <span className="text-sm font-bold uppercase tracking-tight">CODEDNA.SYS</span>
          </a>
          <span className="text-xs text-ink-muted">//</span>
          <span className="hidden text-xs uppercase tracking-wider text-ink-muted sm:inline">
            SESSION GATE
          </span>
        </div>
        <div className="flex items-center gap-2">
          <a
            href={landingHref}
            className="border-2 border-light-outline bg-surface px-3 py-1 text-xs font-semibold uppercase transition-colors hover:border-signal-orange dark:border-dark-outline"
          >
            LANDING
          </a>
          <button
            type="button"
            onClick={toggleTheme}
            className="flex items-center gap-1.5 border-2 border-light-outline bg-surface px-3 py-1 text-xs font-semibold uppercase dark:border-dark-outline"
          >
            <span className="inline-block h-2 w-2 bg-signal-orange" />
            <span>{isDark ? 'DARK' : 'LIGHT'}</span>
          </button>
        </div>
      </header>

      {/* Centered Auth Stage (zero sidebar or dashboard behind it) */}
      <main className="relative z-10 flex flex-1 items-center justify-center p-4 sm:p-6">{card}</main>

      {/* Subtle Footer Strip */}
      <footer className="relative z-10 flex items-center justify-between border-t-2 border-light-outline bg-surface/90 px-4 py-2 text-[10px] uppercase tracking-wider text-ink-muted backdrop-blur-md sm:px-6 dark:border-dark-outline">
        <span>CODEDNA ADVERSARIAL LAB</span>
        <span>06-KEY OTP PROTECTED</span>
      </footer>
    </div>
  );
}
