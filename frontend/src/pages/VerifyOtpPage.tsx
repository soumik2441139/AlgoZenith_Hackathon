import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, CheckCircle2, RefreshCw, ShieldCheck } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { OtpCodeInput } from '../components/auth/OtpCodeInput';

export interface OtpChallengeState {
  challengeId: string;
  emailMasked: string;
  expiresAtMs: number;
  resendAvailableAtMs: number;
  deliveryStatus?: string;
}

const STORAGE_KEY = 'codedna_otp_challenge_meta';

export function saveOtpChallengeMeta(state: OtpChallengeState): void {
  try {
    // Store ONLY non-sensitive challenge metadata (NEVER store raw OTPs)
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // ignore storage quota errors
  }
}

export function loadOtpChallengeMeta(): OtpChallengeState | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<OtpChallengeState>;
    if (!parsed.challengeId || !parsed.emailMasked) return null;
    return {
      challengeId: String(parsed.challengeId),
      emailMasked: String(parsed.emailMasked),
      expiresAtMs: Number(parsed.expiresAtMs || 0),
      resendAvailableAtMs: Number(parsed.resendAvailableAtMs || 0),
      deliveryStatus: parsed.deliveryStatus,
    };
  } catch {
    return null;
  }
}

export function clearOtpChallengeMeta(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // ignore
  }
}

function formatCountdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
}

export function VerifyOtpPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const routeState = (location.state as OtpChallengeState | null) || null;
  const searchParams = new URLSearchParams(location.search);
  const legacyLinkToken = (searchParams.get('token') || '').trim();

  const [challenge, setChallenge] = useState<OtpChallengeState | null>(() => {
    if (routeState?.challengeId) {
      saveOtpChallengeMeta(routeState);
      return routeState;
    }
    return loadOtpChallengeMeta();
  });

  const [otp, setOtp] = useState('');
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [submitting, setSubmitting] = useState(false);
  const [resending, setResending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [verified, setVerified] = useState(false);
  const [linkVerifying, setLinkVerifying] = useState(false);

  // Sync state when navigating to /verify-email again with a fresh challenge
  useEffect(() => {
    if (routeState?.challengeId && routeState.challengeId !== challenge?.challengeId) {
      saveOtpChallengeMeta(routeState);
      setChallenge(routeState);
      setOtp('');
      setError(null);
      setNotice(null);
      setVerified(false);
    }
  }, [routeState, challenge?.challengeId]);

  // Backward-compatible legacy verification link support (/verify-email?token=...)
  useEffect(() => {
    if (!legacyLinkToken) return;
    let cancelled = false;
    setLinkVerifying(true);
    setError(null);
    api
      .authVerifyEmailLink(legacyLinkToken)
      .then((res) => {
        if (cancelled) return;
        clearOtpChallengeMeta();
        setVerified(true);
        setNotice(res.message || 'Email verified. You may now sign in.');
      })
      .catch((err) => {
        if (cancelled) return;
        setError(formatErrorForDisplay(err));
      })
      .finally(() => {
        if (!cancelled) setLinkVerifying(false);
      });
    return () => {
      cancelled = true;
    };
  }, [legacyLinkToken]);

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!verified) return;
    const redirectTimer = window.setTimeout(() => navigate('/', { replace: true }), 1400);
    return () => window.clearTimeout(redirectTimer);
  }, [verified, navigate]);

  const expiresInSec = challenge ? Math.max(0, Math.ceil((challenge.expiresAtMs - nowMs) / 1000)) : 0;
  const resendInSec = challenge ? Math.max(0, Math.ceil((challenge.resendAvailableAtMs - nowMs) / 1000)) : 0;
  const isExpired = Boolean(challenge && expiresInSec <= 0);

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!challenge || submitting || otp.length !== 6) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      await api.authVerifyOtp({ challenge_id: challenge.challengeId, otp });
      clearOtpChallengeMeta();
      setVerified(true);
      await queryClient.invalidateQueries();
    } catch (err) {
      setError(formatErrorForDisplay(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (!challenge || resending || resendInSec > 0) return;
    setError(null);
    setNotice(null);
    setResending(true);
    try {
      const res = await api.authResendOtp({ challenge_id: challenge.challengeId });
      const now = Date.now();
      const updated: OtpChallengeState = {
        challengeId: res.challenge_id,
        emailMasked: res.email_masked || challenge.emailMasked,
        expiresAtMs: now + res.expires_in * 1000,
        resendAvailableAtMs: now + res.resend_available_in * 1000,
        deliveryStatus: res.email_delivery_status,
      };
      saveOtpChallengeMeta(updated);
      setChallenge(updated);
      setOtp('');
      setNotice('A new 6-digit verification code has been requested. Previous codes are now invalid.');
    } catch (err) {
      setError(formatErrorForDisplay(err));
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[75vh] max-w-md flex-col justify-center py-8 font-mono">
      <div className="border-2 border-light-outline bg-light-surface p-6 dark:border-dark-outline dark:bg-dark-surface">
        <div className="flex items-center justify-between border-b-2 border-light-outline pb-4 dark:border-dark-outline">
          <div className="flex items-center gap-2">
            <span className="inline-block h-3.5 w-3.5 border-2 border-light-outline bg-signal-orange dark:border-dark-outline" />
            <span className="text-xs font-bold uppercase tracking-wider">
              CODEDNA<span className="text-signal-orange">.SYS</span> // VERIFY
            </span>
          </div>
          <ShieldCheck className="h-5 w-5 text-signal-orange" aria-hidden="true" />
        </div>

        {verified ? (
          <div className="mt-6 space-y-4 text-center">
            <CheckCircle2 className="mx-auto h-10 w-10 text-pass" aria-hidden="true" />
            <h2 className="text-base font-bold uppercase tracking-wider text-pass">Email Verified</h2>
            <p className="text-xs text-ink-muted">
              Your CodeDNA account is verified and authenticated. Entering the studio...
            </p>
            <Link
              to="/"
              className="inline-block border-2 border-light-outline bg-signal-orange px-4 py-2 text-xs font-bold uppercase text-on-signal-orange dark:border-dark-outline"
            >
              Open Workspace →
            </Link>
          </div>
        ) : linkVerifying ? (
          <div className="mt-6 space-y-3 text-center">
            <h2 className="text-base font-bold uppercase tracking-wider">Verifying Email Link...</h2>
            <p className="text-xs text-ink-muted">Validating your single-use verification token with CodeDNA.</p>
          </div>
        ) : !challenge ? (
          <div className="mt-6 space-y-4">
            <h2 className="text-base font-bold uppercase tracking-wider">
              {legacyLinkToken && error ? 'Verification Link Invalid' : 'No active verification challenge'}
            </h2>
            {error ? (
              <p className="border-2 border-fail bg-fail/10 px-3 py-2 text-xs text-fail" role="alert">
                {error}
              </p>
            ) : (
              <p className="text-xs leading-relaxed text-ink-muted">
                Your verification session has expired or was not started in this tab. Return to the application to register or sign in.
              </p>
            )}
            <Link
              to="/"
              className="inline-flex items-center gap-2 border-2 border-light-outline bg-light-primary px-4 py-2 text-xs font-bold uppercase text-light-on-primary dark:border-dark-outline dark:bg-dark-primary dark:text-dark-on-primary"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Return to CodeDNA
            </Link>
          </div>
        ) : (
          <form onSubmit={handleVerify} className="mt-5 space-y-5">
            <div className="space-y-1.5">
              <h2 className="text-lg font-bold uppercase tracking-tight">Verify your email</h2>
              <p className="text-xs leading-relaxed text-ink-muted">
                Verification email requested for{' '}
                <span className="font-semibold text-ink">{challenge.emailMasked}</span>. Enter the 6-digit code from
                your inbox to activate your account.
              </p>
            </div>

            <OtpCodeInput
              value={otp}
              onChange={(next) => {
                setOtp(next);
                if (error) setError(null);
              }}
              disabled={submitting}
              hasError={Boolean(error)}
            />

            <div className="flex items-center justify-between border border-border bg-canvas/70 px-3 py-2 text-[11px] text-ink-muted">
              <span>CODE EXPIRES IN</span>
              <span className={isExpired ? 'font-bold text-fail' : 'font-bold text-ink'}>
                {isExpired ? 'EXPIRED' : formatCountdown(expiresInSec)}
              </span>
            </div>

            {notice && (
              <p role="status" className="border border-pass/50 bg-pass/10 px-3 py-2 text-xs text-pass">
                {notice}
              </p>
            )}
            {error && (
              <p role="alert" className="border border-fail/60 bg-fail/10 px-3 py-2 text-xs text-fail">
                {error}
              </p>
            )}

            <button
              type="submit"
              disabled={submitting || otp.length !== 6 || isExpired}
              className="split-cap-btn flex w-full items-stretch border-2 border-light-outline font-mono text-xs font-bold uppercase dark:border-dark-outline disabled:cursor-not-allowed disabled:opacity-50"
            >
              <span
                aria-hidden="true"
                className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline"
              >
                →
              </span>
              <span className="flex flex-1 items-center justify-center bg-light-primary py-2.5 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                {submitting ? 'Verifying...' : 'Verify Email'}
              </span>
            </button>

            <div className="flex items-center justify-between border-t border-border pt-4 text-[11px]">
              <button
                type="button"
                disabled={resending || resendInSec > 0}
                onClick={handleResend}
                className="inline-flex items-center gap-1.5 uppercase text-signal-orange hover:underline disabled:cursor-not-allowed disabled:text-ink-muted disabled:no-underline"
              >
                <RefreshCw className={`h-3 w-3 ${resending ? 'animate-spin' : ''}`} />
                {resending
                  ? 'Requesting...'
                  : resendInSec > 0
                  ? `Resend code in ${resendInSec}s`
                  : 'Resend code'}
              </button>

              <button
                type="button"
                onClick={() => {
                  clearOtpChallengeMeta();
                  navigate('/');
                }}
                className="uppercase text-ink-muted hover:text-ink"
              >
                Change email
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
