import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Check, RefreshCw, ShieldCheck } from 'lucide-react';
import { api, formatErrorForDisplay } from '../services/api';
import { OtpCodeInput } from '../components/auth/OtpCodeInput';
import { AuthSecurityBackdrop } from '../components/auth/AuthSecurityBackdrop';
import { queueProfileOverviewTransition } from '../components/preloaders/ProfileToOverviewTransition';
import { safeNextPath } from '../auth/safeNext';

export interface OtpChallengeState {
  challengeId: string;
  emailMasked: string;
  expiresAtMs: number;
  resendAvailableAtMs: number;
  resendCooldownSec?: number;
  deliveryStatus?: string;
}

const STORAGE_KEY = 'codedna_otp_challenge_meta';

export function saveOtpChallengeMeta(meta: OtpChallengeState): void {
  try {
    // Only non-sensitive challenge metadata is stored; raw OTP is NEVER stored client-side.
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(meta));
  } catch {
    // Ignore storage failures (private browsing / restricted storage)
  }
}

export function loadOtpChallengeMeta(): OtpChallengeState | null {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<OtpChallengeState>;
    if (!parsed || typeof parsed.challengeId !== 'string' || !parsed.challengeId) return null;
    return {
      challengeId: parsed.challengeId,
      emailMasked: typeof parsed.emailMasked === 'string' ? parsed.emailMasked : 'your email',
      expiresAtMs: typeof parsed.expiresAtMs === 'number' ? parsed.expiresAtMs : Date.now() + 300_000,
      resendAvailableAtMs: typeof parsed.resendAvailableAtMs === 'number' ? parsed.resendAvailableAtMs : Date.now(),
      resendCooldownSec: typeof parsed.resendCooldownSec === 'number' ? parsed.resendCooldownSec : 60,
      deliveryStatus: typeof parsed.deliveryStatus === 'string' ? parsed.deliveryStatus : undefined,
    };
  } catch {
    return null;
  }
}

export function clearOtpChallengeMeta(): void {
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore
  }
}

function formatTtl(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
}

function formatResendClock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, '0')}`;
}

/**
 * 3D Fibonacci Particle Sphere Reticle Canvas (from Stitch Credential Verification Mono).
 */
function ParticleSphereReticle({ verified }: { verified: boolean }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const verifiedRef = useRef(verified);
  verifiedRef.current = verified;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    const size = 128;
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const points: { x: number; y: number; z: number; accent: boolean }[] = [];
    const count = 260;
    const goldenAngle = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < count; i++) {
      const y = 1 - (i / (count - 1)) * 2;
      const radius = Math.sqrt(1 - y * y);
      const theta = goldenAngle * i;
      points.push({
        x: Math.cos(theta) * radius,
        y,
        z: Math.sin(theta) * radius,
        accent: i % 5 === 0,
      });
    }

    let angleY = 0;
    let angleX = 0.28;
    let rafId: number | null = null;
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const draw = () => {
      const isDark = document.documentElement.classList.contains('dark');
      const isVer = verifiedRef.current;
      ctx.clearRect(0, 0, size, size);

      const speed = isVer ? 0.022 : 0.009;
      if (!reduceMotion) {
        angleY += speed;
        angleX = 0.28 + Math.sin(angleY * 0.5) * 0.12;
      }

      const cosY = Math.cos(angleY);
      const sinY = Math.sin(angleY);
      const cosX = Math.cos(angleX);
      const sinX = Math.sin(angleX);
      const cx = size / 2;
      const cy = size / 2;
      const R = 48;

      const projected = points
        .map((p) => {
          const x1 = p.x * cosY - p.z * sinY;
          const z1 = p.z * cosY + p.x * sinY;
          const y2 = p.y * cosX - z1 * sinX;
          const z2 = z1 * cosX + p.y * sinX;
          return { x: cx + x1 * R, y: cy + y2 * R, z: z2, accent: p.accent };
        })
        .sort((a, b) => a.z - b.z);

      for (const pt of projected) {
        const depth = (pt.z + 1) / 2;
        const alpha = 0.2 + depth * 0.78;
        const r = 1.0 + depth * 1.1;
        if (pt.accent) {
          ctx.fillStyle = isVer
            ? `rgba(34, 197, 94, ${alpha.toFixed(2)})`
            : `rgba(234, 88, 12, ${alpha.toFixed(2)})`;
        } else {
          ctx.fillStyle = isDark
            ? `rgba(242, 239, 230, ${(alpha * 0.8).toFixed(2)})`
            : `rgba(10, 10, 10, ${(alpha * 0.8).toFixed(2)})`;
        }
        ctx.fillRect(pt.x - r / 2, pt.y - r / 2, r, r);
      }

      if (!reduceMotion) {
        rafId = window.requestAnimationFrame(draw);
      }
    };

    draw();
    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <div className="relative flex h-32 w-32 sm:h-40 sm:w-40 items-center justify-center">
      <div className="pointer-events-none absolute inset-0 rounded-full border border-dashed border-light-outline-variant dark:border-dark-outline-variant animate-spin-slow" />
      <div className="pointer-events-none absolute inset-2 rounded-full border border-light-outline-variant/60 dark:border-dark-outline-variant/60 animate-spin-reverse" />
      <div className="relative flex h-28 w-28 sm:h-32 sm:w-32 items-center justify-center overflow-hidden rounded-full border-2 border-light-outline bg-light-surface-container-low dark:border-dark-outline dark:bg-dark-background">
        <canvas ref={canvasRef} width={128} height={128} className="block h-28 w-28 sm:h-32 sm:w-32" />
        {verified && (
          <div className="absolute inset-0 flex items-center justify-center border-2 border-pass bg-pass/15 text-pass">
            <ShieldCheck className="h-10 w-10" aria-hidden="true" />
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * Brutalist Split-Cap Resend Code Button with Fluid Water-Fill Canvas & Rolling Digits.
 */
function SplitCapResendButton({
  phase,
  resendInSec,
  totalCooldownSec,
  onResend,
}: {
  phase: 'cooling' | 'ready' | 'sending' | 'sent';
  resendInSec: number;
  totalCooldownSec: number;
  onResend: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const progressRef = useRef(0);
  const prevTimeRef = useRef('');

  const safeTotal = Math.max(1, totalCooldownSec);
  const progress = Math.max(0, Math.min(1, (safeTotal - resendInSec) / safeTotal));
  progressRef.current = progress;

  useEffect(() => {
    if (phase !== 'cooling') return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let rafId: number | null = null;

    const draw = (now: number) => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) {
        if (!reduceMotion) rafId = window.requestAnimationFrame(draw);
        return;
      }
      const dpr = window.devicePixelRatio || 1;
      const targetW = Math.round(rect.width * dpr);
      const targetH = Math.round(rect.height * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      const w = rect.width;
      const h = rect.height;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const baseX = Math.max(0, Math.min(w, progressRef.current * w));
      if (baseX > 0.5) {
        if (reduceMotion) {
          ctx.fillStyle = 'rgba(234, 88, 12, 0.22)';
          ctx.fillRect(0, 0, baseX, h);
          ctx.fillStyle = 'rgba(234, 88, 12, 0.72)';
          ctx.fillRect(Math.max(0, baseX - 2), 0, 2, h);
        } else {
          const t = now * 0.001;
          const edgeAmp = Math.min(5.5, baseX * 0.35, (w - baseX) * 0.45 + 1.5);

          ctx.beginPath();
          ctx.moveTo(0, 0);
          for (let y = 0; y <= h; y += 2) {
            const wave =
              Math.sin(y * 0.16 - t * 3.4) * (edgeAmp * 0.75) +
              Math.cos(y * 0.09 + t * 2.1) * (edgeAmp * 0.35);
            ctx.lineTo(Math.max(0, Math.min(w, baseX + wave + 2)), y);
          }
          ctx.lineTo(0, h);
          ctx.closePath();
          ctx.fillStyle = 'rgba(234, 88, 12, 0.14)';
          ctx.fill();

          ctx.beginPath();
          ctx.moveTo(0, 0);
          const crestPts: [number, number][] = [];
          for (let y = 0; y <= h; y += 2) {
            const wave =
              Math.sin(y * 0.19 + t * 4.2) * edgeAmp +
              Math.cos(y * 0.11 - t * 2.6) * (edgeAmp * 0.45);
            const px = Math.max(0, Math.min(w, baseX + wave));
            ctx.lineTo(px, y);
            crestPts.push([px, y]);
          }
          ctx.lineTo(0, h);
          ctx.closePath();
          const grad = ctx.createLinearGradient(0, 0, Math.max(1, baseX + edgeAmp), 0);
          grad.addColorStop(0, 'rgba(234, 88, 12, 0.16)');
          grad.addColorStop(0.82, 'rgba(234, 88, 12, 0.28)');
          grad.addColorStop(1, 'rgba(234, 88, 12, 0.42)');
          ctx.fillStyle = grad;
          ctx.fill();

          if (crestPts.length > 1) {
            ctx.beginPath();
            ctx.moveTo(crestPts[0][0], crestPts[0][1]);
            for (let i = 1; i < crestPts.length; i++) {
              ctx.lineTo(crestPts[i][0], crestPts[i][1]);
            }
            ctx.strokeStyle = 'rgba(234, 88, 12, 0.78)';
            ctx.lineWidth = 1.75;
            ctx.stroke();
          }
        }
      }

      if (!reduceMotion) {
        rafId = window.requestAnimationFrame(draw);
      }
    };

    rafId = window.requestAnimationFrame(draw);
    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
  }, [phase, resendInSec]);

  const timeStr = formatResendClock(resendInSec);
  const prevStr = prevTimeRef.current;
  useEffect(() => {
    prevTimeRef.current = phase === 'cooling' ? timeStr : '';
  }, [phase, timeStr]);

  const btnClasses =
    phase === 'cooling'
      ? 'border-light-outline-variant dark:border-dark-outline-variant bg-light-surface-container-low dark:bg-dark-background text-ink-muted cursor-not-allowed'
      : phase === 'sent'
        ? 'border-pass bg-pass/10 text-pass cursor-default'
        : 'border-light-outline dark:border-dark-outline bg-light-primary dark:bg-dark-primary text-light-on-primary dark:text-dark-on-primary cursor-pointer active:scale-[0.97]';

  const capClasses =
    phase === 'cooling'
      ? 'border-light-outline-variant dark:border-dark-outline-variant'
      : phase === 'sent'
        ? 'border-pass bg-pass text-white'
        : 'border-light-outline dark:border-dark-outline bg-signal-orange text-on-signal-orange';

  return (
    <button
      type="button"
      onClick={onResend}
      disabled={phase !== 'ready'}
      aria-disabled={phase !== 'ready'}
      className={`group relative inline-flex h-10 items-stretch overflow-hidden border-2 font-mono text-xs uppercase tracking-wider transition-all duration-150 ${btnClasses}`}
    >
      {phase === 'cooling' && (
        <canvas
          ref={canvasRef}
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 h-full w-full"
        />
      )}
      <span className={`relative z-10 flex w-10 items-center justify-center border-r-2 transition-colors ${capClasses}`}>
        {phase === 'sent' ? (
          <Check className="h-4 w-4 animate-resend-pop" aria-hidden="true" />
        ) : (
          <RefreshCw
            className={`h-4 w-4 ${
              phase === 'sending'
                ? 'animate-resend-spin'
                : phase === 'ready'
                  ? 'animate-resend-wake'
                  : 'opacity-60'
            }`}
            aria-hidden="true"
          />
        )}
      </span>
      <span className="relative z-10 flex min-w-[164px] items-center justify-center gap-1.5 px-4">
        <span className={`font-mono text-xs uppercase ${phase !== 'cooling' ? 'font-bold animate-label-slide' : ''}`}>
          {phase === 'cooling'
            ? 'RESEND IN'
            : phase === 'sending'
              ? 'SENDING...'
              : phase === 'sent'
                ? 'CODE SENT'
                : 'RESEND CODE'}
        </span>
        {phase === 'cooling' && (
          <span className="inline-flex items-center font-mono text-xs font-semibold tabular-nums text-ink">
            {timeStr.split('').map((ch, i) => (
              <span key={i} className="inline-block h-[1.2em] overflow-hidden leading-[1.2em]">
                <span
                  key={`${i}-${ch}`}
                  className={`inline-block ${prevStr && prevStr[i] !== ch ? 'animate-digit-roll' : ''}`}
                >
                  {ch}
                </span>
              </span>
            ))}
          </span>
        )}
      </span>
    </button>
  );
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
  const [resendState, setResendState] = useState<'idle' | 'sending' | 'sent'>('idle');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [verified, setVerified] = useState(false);
  const [verifiedSession, setVerifiedSession] = useState(false);
  const [linkVerifying, setLinkVerifying] = useState(false);
  const [isDark, setIsDark] = useState(() => document.documentElement.classList.contains('dark'));

  const toggleTheme = () => {
    const nextDark = !document.documentElement.classList.contains('dark');
    document.documentElement.classList.toggle('dark', nextDark);
    setIsDark(nextDark);
    try {
      window.localStorage.setItem('codedna-theme', nextDark ? 'dark' : 'light');
    } catch {
      // Ignore
    }
  };

  const lastRouteChallengeIdRef = useRef<string | null>(routeState?.challengeId ?? null);
  const dispatchedLinkTokenRef = useRef<string | null>(null);

  // Sync state ONLY when navigation supplies a genuinely new routeState.challengeId
  useEffect(() => {
    const incomingId = routeState?.challengeId ?? null;
    if (incomingId && incomingId !== lastRouteChallengeIdRef.current) {
      lastRouteChallengeIdRef.current = incomingId;
      saveOtpChallengeMeta(routeState!);
      setChallenge(routeState!);
      setOtp('');
      setError(null);
      setNotice(null);
      setVerified(false);
      setVerifiedSession(false);
    }
  }, [routeState]);

  // Backward-compatible legacy verification link support (/verify-email?token=...)
  // Ref guard prevents React 18 <StrictMode> double-invocation from re-submitting a single-use token.
  useEffect(() => {
    if (!legacyLinkToken || dispatchedLinkTokenRef.current === legacyLinkToken) return;
    dispatchedLinkTokenRef.current = legacyLinkToken;
    setLinkVerifying(true);
    setError(null);
    api
      .authVerifyEmailLink(legacyLinkToken)
      .then((res) => {
        clearOtpChallengeMeta();
        setVerified(true);
        setNotice(res.message || 'Email verified. You may now sign in.');
      })
      .catch((err) => {
        setError(formatErrorForDisplay(err));
      })
      .finally(() => {
        setLinkVerifying(false);
      });
  }, [legacyLinkToken]);

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!verified) return;
    const next = safeNextPath(new URLSearchParams(location.search).get('next'));
    const target = verifiedSession ? next : `/login?next=${encodeURIComponent(next)}`;
    const redirectTimer = window.setTimeout(() => navigate(target, { replace: true }), 1400);
    return () => window.clearTimeout(redirectTimer);
  }, [verified, verifiedSession, location.search, navigate]);

  const expiresInSec = challenge ? Math.max(0, Math.ceil((challenge.expiresAtMs - nowMs) / 1000)) : 0;
  const resendInSec = challenge ? Math.max(0, Math.ceil((challenge.resendAvailableAtMs - nowMs) / 1000)) : 0;
  const isExpired = Boolean(challenge && expiresInSec <= 0);
  const resendPhase: 'cooling' | 'ready' | 'sending' | 'sent' =
    resendState === 'sending'
      ? 'sending'
      : resendState === 'sent'
        ? 'sent'
        : resendInSec > 0
          ? 'cooling'
          : 'ready';

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!challenge || submitting || otp.length !== 6) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      await api.authVerifyOtp({ challenge_id: challenge.challengeId, otp });
      clearOtpChallengeMeta();
      queueProfileOverviewTransition(challenge.emailMasked);
      setVerifiedSession(true);
      setVerified(true);
      await queryClient.invalidateQueries();
    } catch (err) {
      setError(formatErrorForDisplay(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (!challenge || resendPhase !== 'ready') return;
    setError(null);
    setNotice(null);
    setResendState('sending');
    try {
      const res = await api.authResendOtp({ challenge_id: challenge.challengeId });
      const now = Date.now();
      const cooldownSec = res.resend_available_in || 60;
      const updated: OtpChallengeState = {
        challengeId: res.challenge_id,
        emailMasked: res.email_masked || challenge.emailMasked,
        expiresAtMs: now + (res.expires_in || 300) * 1000,
        resendAvailableAtMs: now + cooldownSec * 1000,
        resendCooldownSec: cooldownSec,
        deliveryStatus: res.email_delivery_status,
      };
      lastRouteChallengeIdRef.current = updated.challengeId;
      saveOtpChallengeMeta(updated);
      setChallenge(updated);
      navigate(location.pathname, { replace: true, state: updated });
      setOtp('');
      setNotice('New 06-key verification code requested. Previous code invalidated.');
      setResendState('sent');
      window.setTimeout(() => setResendState('idle'), 1200);
    } catch (err) {
      setError(formatErrorForDisplay(err));
      setResendState('idle');
    }
  };

  const handleClear = () => {
    setOtp('');
    setError(null);
  };

  const signatureStatus = verified
    ? 'SIGNATURE MATCHING COMPLETE'
    : submitting
      ? 'VALIDATING 06-KEY SIGNATURE...'
      : isExpired
        ? 'KEY SIGNATURE EXPIRED — REQUEST NEW CODE'
        : otp.length === 0
          ? 'AWAITING KEY SIGNATURE...'
          : `ENTERING SIGNATURE: ${otp.length} / 6`;

  return (
    <div className="relative flex min-h-screen flex-col overflow-x-hidden bg-canvas font-mono text-ink antialiased">
      <AuthSecurityBackdrop />

      {/* TOP BAR (Stitch Credential Verification Mono) */}
      <header className="relative z-10 flex h-14 items-center justify-between gap-3 border-b-2 border-light-outline bg-surface/90 px-6 backdrop-blur-md dark:border-dark-outline">
        <div className="flex items-center gap-3">
          <Link to="/" className="flex items-center gap-2">
            <span className="inline-block h-3.5 w-3.5 border-2 border-light-outline bg-signal-orange dark:border-dark-outline" />
            <span className="text-sm font-bold uppercase tracking-tight">CODEDNA.SYS</span>
          </Link>
          <span className="text-xs text-ink-muted">//</span>
          <span className="hidden text-xs uppercase tracking-wider text-ink-muted sm:inline">
            NODE AUTHENTICATION
          </span>
        </div>
        <div className="flex items-center gap-2">
          <Link
            to="/"
            className="border-2 border-light-outline bg-surface px-3 py-1 text-xs font-semibold uppercase transition-colors hover:bg-light-surface-container dark:border-dark-outline dark:hover:bg-dark-surface-container"
          >
            {verified ? 'CONSOLE' : 'SIGN IN'}
          </Link>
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

      {/* CENTERED AUTH STAGE */}
      <main className="relative z-10 flex flex-1 items-center justify-center p-4 sm:p-6">
        <section className="cdna-glass-card relative w-full max-w-md overflow-hidden">
          <span className="pointer-events-none absolute left-2 top-2 z-20 h-2.5 w-2.5 border-l-2 border-t-2 border-signal-orange" />
          <span className="pointer-events-none absolute right-2 top-2 z-20 h-2.5 w-2.5 border-r-2 border-t-2 border-light-outline/40 dark:border-light-background/50" />
          <span className="pointer-events-none absolute bottom-2 left-2 z-20 h-2.5 w-2.5 border-b-2 border-l-2 border-light-outline/40 dark:border-light-background/50" />
          <span className="pointer-events-none absolute bottom-2 right-2 z-20 h-2.5 w-2.5 border-b-2 border-r-2 border-signal-orange" />
          {/* Card Header Strip */}
          <div className="flex items-center justify-between border-b-2 border-light-outline bg-light-surface-container-low px-4 py-2 dark:border-dark-outline dark:bg-dark-surface-container">
            <div className="flex items-center gap-2">
              <span
                className={`inline-block h-2 w-2 ${
                  verified ? 'bg-pass' : error ? 'bg-fail' : 'bg-signal-orange'
                }`}
              />
              <span className="text-xs font-semibold uppercase tracking-wider">
                SECURITY HUB // 06-KEY
              </span>
            </div>
            <span className="text-xs tabular-nums text-ink-muted">
              {verified
                ? 'TTL VERIFIED'
                : challenge
                  ? isExpired
                    ? 'TTL EXPIRED'
                    : `TTL ${formatTtl(expiresInSec)}`
                  : 'TTL --:--'}
            </span>
          </div>

          {/* Card Body */}
          <div className="flex flex-col items-center gap-5 p-5 sm:gap-6 sm:p-8">
            {/* 3D Particle Sphere Reticle */}
            <ParticleSphereReticle verified={verified} />

            {verified ? (
              <div className="w-full space-y-4 text-center">
                <h1 className="text-xl font-bold uppercase tracking-tight text-pass">
                  EMAIL VERIFIED
                </h1>
                <p className="text-xs leading-relaxed text-ink-muted">
                  {notice || 'Session authorization validated by Security Hub. Entering the studio...'}
                </p>
                <div className="pt-2">
                  <Link
                    to="/"
                    className="inline-flex h-10 items-stretch border-2 border-light-outline text-xs font-bold uppercase dark:border-dark-outline"
                  >
                    <span className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-pass text-white dark:border-dark-outline">
                      →
                    </span>
                    <span className="flex items-center justify-center bg-light-primary px-5 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                      OPEN WORKSPACE
                    </span>
                  </Link>
                </div>
              </div>
            ) : linkVerifying ? (
              <div className="w-full space-y-3 text-center">
                <h1 className="text-xl font-bold uppercase tracking-tight">
                  VERIFYING EMAIL LINK
                </h1>
                <p className="text-xs text-ink-muted">
                  Validating your single-use verification token with Security Hub...
                </p>
              </div>
            ) : !challenge ? (
              <div className="w-full space-y-4 text-center">
                <h1 className="text-xl font-bold uppercase tracking-tight">
                  {legacyLinkToken && error ? 'VERIFICATION LINK INVALID' : 'NO ACTIVE CHALLENGE'}
                </h1>
                {error ? (
                  <p className="border-2 border-fail bg-fail/10 px-3 py-2 text-xs text-fail" role="alert">
                    {error}
                  </p>
                ) : (
                  <p className="text-xs leading-relaxed text-ink-muted">
                    Your verification session has expired or was not started in this tab. Return to CodeDNA to register or sign in.
                  </p>
                )}
                <Link
                  to="/"
                  className="inline-flex h-10 items-stretch border-2 border-light-outline text-xs font-bold uppercase dark:border-dark-outline"
                >
                  <span className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline">
                    ←
                  </span>
                  <span className="flex items-center justify-center bg-light-primary px-5 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                    RETURN TO CODEDNA
                  </span>
                </Link>
              </div>
            ) : (
              <form onSubmit={handleVerify} className="flex w-full flex-col items-center gap-5">
                {/* Title & Masked Email Copy */}
                <div className="max-w-xs space-y-2 text-center">
                  <h1 className="text-2xl font-bold uppercase tracking-tight">
                    ENTER CREDENTIALS
                  </h1>
                  <p className="text-xs leading-relaxed text-ink-muted">
                    Verification email requested for{' '}
                    <span className="font-bold text-ink">{challenge.emailMasked}</span>. Enter the
                    6-digit code to activate your node.
                  </p>
                </div>

                {/* 6-Digit Brutalist OTP Input */}
                <div className="flex w-full flex-col items-center gap-3">
                  <OtpCodeInput
                    value={otp}
                    onChange={(next) => {
                      setOtp(next);
                      if (error) setError(null);
                    }}
                    disabled={submitting || isExpired}
                    hasError={Boolean(error)}
                    verified={verified}
                    autoFocus
                  />

                  <div className="flex min-h-[20px] items-center justify-center text-center">
                    <span
                      className={`text-[11px] font-semibold uppercase tracking-wider ${
                        isExpired
                          ? 'text-fail'
                          : verified
                            ? 'text-pass'
                            : 'text-ink-muted'
                      }`}
                    >
                      {signatureStatus}
                    </span>
                  </div>

                  {error && (
                    <div
                      role="alert"
                      className="w-full border-2 border-fail bg-fail/10 px-3 py-2 text-center text-xs text-fail"
                    >
                      {error}
                    </div>
                  )}

                  {notice && (
                    <div
                      role="status"
                      className="w-full border-2 border-pass bg-pass/10 px-3 py-2 text-center text-xs text-pass"
                    >
                      {notice}
                    </div>
                  )}

                  {/* Fluid Water-Fill Split-Cap Resend Code Button */}
                  <SplitCapResendButton
                    phase={resendPhase}
                    resendInSec={resendInSec}
                    totalCooldownSec={challenge.resendCooldownSec || 60}
                    onResend={handleResend}
                  />

                  {!verified && (
                    <p className="max-w-xs text-center text-[11px] leading-relaxed text-ink-muted">
                      {isExpired
                        ? 'This code has expired. Request a new code above to continue.'
                        : 'Email delayed? Check Spam/Promotions or request a fresh code once the cooldown ends.'}
                    </p>
                  )}
                </div>

                {/* Action Row: CLEAR + VERIFY EMAIL */}
                <div className="flex w-full items-center justify-between gap-2.5 border-t border-light-outline-variant pt-4 dark:border-dark-outline-variant">
                  <button
                    type="button"
                    onClick={handleClear}
                    disabled={submitting || otp.length === 0}
                    className="h-10 border-2 border-light-outline bg-surface px-4 text-xs font-semibold uppercase transition-colors hover:bg-light-surface-container disabled:opacity-40 dark:border-dark-outline dark:hover:bg-dark-surface-container"
                  >
                    CLEAR
                  </button>
                  <button
                    type="submit"
                    disabled={submitting || isExpired || otp.length !== 6}
                    aria-label="Verify Email"
                    className="inline-flex h-10 flex-1 items-stretch border-2 border-light-outline text-xs font-bold uppercase disabled:cursor-not-allowed disabled:opacity-50 dark:border-dark-outline"
                  >
                    <span className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-signal-orange font-bold text-on-signal-orange dark:border-dark-outline">
                      →
                    </span>
                    <span className="flex flex-1 items-center justify-center bg-light-primary px-4 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                      {submitting ? 'VERIFYING...' : 'VERIFY EMAIL'}
                    </span>
                  </button>
                </div>

                <div className="flex w-full items-center justify-between text-[11px] text-ink-muted">
                  <span>Check spam if delayed</span>
                  <button
                    type="button"
                    onClick={() => {
                      clearOtpChallengeMeta();
                      navigate('/');
                    }}
                    className="underline hover:text-ink"
                  >
                    Change email
                  </button>
                </div>
              </form>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
