import { useEffect, useState } from 'react';

const TRANSITION_STORAGE_KEY = 'codedna_profile_overview_transition';
export const PROFILE_TRANSITION_EVENT = 'codedna:profile-transition';
const GLYPHS = '01#@$%&*+=-_';

export interface ProfileTransitionPayload {
  operatorHandle: string;
  queuedAt: number;
}

export function queueProfileOverviewTransition(operatorHandle?: string | null): void {
  try {
    const raw = (operatorHandle || '@DEV_01').trim();
    const normalized = raw.startsWith('@')
      ? raw.toUpperCase()
      : `@${raw.split('@')[0].replace(/[^a-zA-Z0-9_]/g, '_').slice(0, 14).toUpperCase() || 'DEV_01'}`;
    const payload: ProfileTransitionPayload = {
      operatorHandle: normalized,
      queuedAt: Date.now(),
    };
    window.sessionStorage.setItem(TRANSITION_STORAGE_KEY, JSON.stringify(payload));
    window.dispatchEvent(
      new CustomEvent<ProfileTransitionPayload>(PROFILE_TRANSITION_EVENT, { detail: payload }),
    );
  } catch {
    // Ignore storage errors
  }
}

export function pendingProfileOverviewTransition(): ProfileTransitionPayload | null {
  try {
    const raw = window.sessionStorage.getItem(TRANSITION_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ProfileTransitionPayload>;
    if (typeof parsed.queuedAt === 'number' && Date.now() - parsed.queuedAt > 30_000) {
      return null;
    }
    return {
      operatorHandle:
        typeof parsed.operatorHandle === 'string' && parsed.operatorHandle
          ? parsed.operatorHandle
          : '@DEV_01',
      queuedAt: typeof parsed.queuedAt === 'number' ? parsed.queuedAt : Date.now(),
    };
  } catch {
    return null;
  }
}

export function clearProfileOverviewTransition(): void {
  try { window.sessionStorage.removeItem(TRANSITION_STORAGE_KEY); } catch { /* storage unavailable */ }
}

function scrambleText(target: string, progress: number): string {
  let out = '';
  for (let i = 0; i < target.length; i++) {
    out +=
      progress >= (i + 1) / target.length
        ? target[i]
        : GLYPHS[Math.floor(Math.random() * GLYPHS.length)];
  }
  return out;
}

/**
 * Stitch Screen 31 / Updated Overview Entry Transition.
 */
export function ProfileToOverviewTransition({
  operatorHandle = '@DEV_01',
  onComplete,
}: {
  operatorHandle?: string;
  onComplete: () => void;
}) {
  const [progress, setProgress] = useState(0);
  const [heroWord, setHeroWord] = useState(operatorHandle);
  const [revealing, setRevealing] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onComplete();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onComplete]);

  useEffect(() => {
    const reduceMotion =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
      onComplete();
      return;
    }

    const startTime = performance.now();
    let rafId = 0;
    let exitTriggered = false;
    let unmountTimer: number | null = null;

    const tick = (now: number) => {
      const elapsed = (now - startTime) / 1000;
      const p = Math.max(0, Math.min(1, elapsed / 1.35));
      setProgress(p);
      setHeroWord(p < 0.5 ? scrambleText(operatorHandle, p * 2) : scrambleText('OVERVIEW', (p - 0.5) * 2));

      if (elapsed >= 1.55 && !exitTriggered) {
        exitTriggered = true;
        setRevealing(true);
        unmountTimer = window.setTimeout(onComplete, 880);
        return;
      }
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
      if (unmountTimer !== null) window.clearTimeout(unmountTimer);
    };
  }, [operatorHandle, onComplete]);

  const pct = Math.round(progress * 100);
  const st0 = progress >= 0.3 ? 'LOCKED' : 'SYNCING...';
  const st1 = progress >= 0.65 ? 'SEEDED' : progress >= 0.3 ? 'INDEXING...' : 'QUEUED';
  const st2 = progress >= 0.98 ? 'MOUNTED' : progress >= 0.65 ? 'MOUNTING...' : 'QUEUED';

  return (
    <div
      role="status"
      aria-live="polite"
      className={`fullscreen-preloader fixed inset-0 z-50 flex items-center justify-center overflow-hidden select-none ${
        revealing ? 'cdna-overview-reveal' : ''
      }`}
    >
      <div className="dot-grid-bg pointer-events-none absolute inset-0 bg-dark-background/45">
        <div className="absolute left-24 top-16 h-80 w-80 rounded-full bg-signal-orange/25 blur-3xl" />
        <div className="absolute bottom-16 right-24 h-80 w-80 rounded-full bg-light-background/14 blur-3xl" />
      </div>
      <div className="cdna-glass-shutter-l absolute inset-y-0 left-0 w-1/2" />
      <div className="cdna-glass-shutter-r absolute inset-y-0 right-0 w-1/2" />

      <div className="cdna-transition-stage relative z-20 w-full max-w-[740px] px-4 sm:px-6">
        <div className="cdna-glass-panel relative overflow-hidden p-5 sm:p-8">
          <span className="absolute left-3 top-3 h-3 w-3 border-l-2 border-t-2 border-signal-orange" />
          <span className="absolute right-3 top-3 h-3 w-3 border-r-2 border-t-2 border-light-background/60" />
          <span className="absolute bottom-3 left-3 h-3 w-3 border-b-2 border-l-2 border-light-background/60" />
          <span className="absolute bottom-3 right-3 h-3 w-3 border-b-2 border-r-2 border-signal-orange" />

          <div className="mb-6 flex items-center justify-between border-b border-light-background/15 pb-3">
            <div className="flex items-center gap-2 font-mono text-xs uppercase">
              <span className="h-2.5 w-2.5 bg-signal-orange shadow-[0_0_12px_rgba(234,88,12,0.95)]" />
              <span className="text-dark-on-surface">PROFILE SETUP COMPLETE</span>
              <span className="text-signal-orange">-&gt;</span>
              <span className="text-dark-on-surface-variant">OVERVIEW</span>
            </div>
            <span className="tabular-nums font-mono text-sm font-bold text-signal-orange">
              {String(pct).padStart(3, '0')}%
            </span>
          </div>

          <div className="mb-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-baseline">
            <div>
              <div className="mb-1 font-mono text-xs uppercase text-dark-on-surface-variant">
                PROVISIONING WORKSPACE
              </div>
              <div className="font-display text-4xl font-bold uppercase leading-none tracking-tight text-dark-on-surface sm:text-[56px]">
                {heroWord}
              </div>
            </div>
            <div className="space-y-1 font-mono text-xs sm:text-right">
              <div className="uppercase text-signal-orange">TRACK: C++17 ADVERSARIAL</div>
              <div className="uppercase text-dark-on-surface-variant">SANDBOX: ISOLATED // 256MB</div>
            </div>
          </div>

          <div className="mb-6 grid grid-cols-1 gap-3 font-mono text-xs sm:grid-cols-3">
            <div className="border border-light-background/15 bg-dark-background/55 p-3">
              <div className="mb-1 uppercase text-dark-on-surface-variant">01. PROFILE</div>
              <div className={progress >= 0.3 ? 'font-semibold text-dark-success' : 'font-semibold text-signal-orange'}>
                {st0}
              </div>
            </div>
            <div className="border border-light-background/15 bg-dark-background/55 p-3">
              <div className="mb-1 uppercase text-dark-on-surface-variant">02. MISTAKE GRAPH</div>
              <div
                className={
                  progress >= 0.65
                    ? 'font-semibold text-dark-success'
                    : progress >= 0.3
                      ? 'font-semibold text-signal-orange'
                      : 'text-dark-on-surface-variant'
                }
              >
                {st1}
              </div>
            </div>
            <div className="border border-light-background/15 bg-dark-background/55 p-3">
              <div className="mb-1 uppercase text-dark-on-surface-variant">03. COMMAND CENTER</div>
              <div className={progress >= 0.65 ? 'font-semibold text-signal-orange' : 'text-dark-on-surface-variant'}>
                {st2}
              </div>
            </div>
          </div>

          <div className="relative h-1.5 w-full overflow-hidden border border-light-background/15 bg-dark-background/80">
            <div
              className="absolute bottom-0 left-0 top-0 bg-signal-orange shadow-[0_0_12px_rgba(234,88,12,0.95)]"
              style={{ width: `${progress * 50}%` }}
            />
            <div
              className="absolute bottom-0 right-0 top-0 bg-light-background shadow-[0_0_10px_rgba(242,239,230,0.85)]"
              style={{ width: `${progress * 50}%` }}
            />
          </div>
        </div>
      </div>

      {!revealing && (
        <button
          type="button"
          onClick={onComplete}
          className="cdna-glass-pill absolute right-4 top-4 z-30 h-8 cursor-pointer px-3 font-mono text-xs uppercase text-dark-on-surface transition-colors hover:border-signal-orange hover:text-signal-orange"
        >
          SKIP [ESC]
        </button>
      )}
    </div>
  );
}
