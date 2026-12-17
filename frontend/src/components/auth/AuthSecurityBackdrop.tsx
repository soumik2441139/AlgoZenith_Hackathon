import { useEffect, useRef, useState } from 'react';

const HANDSHAKE_HASHES = ['0x7FFE_8A10', '0x9A04_C21E', '0x3B11_F009', '0xE482_11C4'];

/**
 * Stitch Screen 37 — Auth Sign-In & Verification Background.
 * Layer 1: Dot matrix + floating ambient refracted orbs + calm center vignette.
 * Layer 2: Opposing-angle diagonal data bus traces canvas with live packets & center perimeter reticle.
 * Layer 3: Peripheral security telemetry in the 4 corners.
 */
export function AuthSecurityBackdrop() {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [hashIdx, setHashIdx] = useState(0);
  const [keyActive, setKeyActive] = useState(true);

  useEffect(() => {
    const interval = window.setInterval(() => {
      setHashIdx((i) => (i + 1) % HANDSHAKE_HASHES.length);
      setKeyActive((prev) => !prev);
    }, 1250);
    return () => window.clearInterval(interval);
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let rafId = 0;
    const start = performance.now();

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(canvas.clientWidth * dpr));
      canvas.height = Math.max(1, Math.floor(canvas.clientHeight * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    resize();
    window.addEventListener('resize', resize);

    const tick = (now: number) => {
      const t = reduceMotion ? 0 : (now - start) / 1000;
      const w = canvas.clientWidth || window.innerWidth;
      const h = canvas.clientHeight || window.innerHeight;
      const isDark = document.documentElement.classList.contains('dark');
      ctx.clearRect(0, 0, w, h);

      ctx.lineWidth = 1;
      for (let i = 0; i < 6; i++) {
        const yOff = i * 44;
        // Top-left -> bottom-right (Signal Orange)
        ctx.strokeStyle = isDark ? 'rgba(234, 88, 12, 0.16)' : 'rgba(234, 88, 12, 0.18)';
        ctx.beginPath();
        ctx.moveTo(0, yOff);
        ctx.lineTo(w * 0.65, yOff + h * 0.55);
        ctx.stroke();

        const pA = (t * 0.22 + i * 0.17) % 1;
        const pxA = w * 0.65 * pA;
        const pyA = yOff + h * 0.55 * pA;
        ctx.fillStyle = 'rgba(234, 88, 12, 0.85)';
        ctx.fillRect(pxA - 2, pyA - 2, 4, 4);

        // Bottom-right -> top-left (Warm Cream / Carbon)
        ctx.strokeStyle = isDark ? 'rgba(242, 239, 230, 0.10)' : 'rgba(10, 10, 10, 0.10)';
        ctx.beginPath();
        ctx.moveTo(w, h - yOff);
        ctx.lineTo(w * 0.35, h - yOff - h * 0.55);
        ctx.stroke();

        const pB = (t * 0.2 + i * 0.19) % 1;
        const pxB = w - w * 0.65 * pB;
        const pyB = h - yOff - h * 0.55 * pB;
        ctx.fillStyle = isDark ? 'rgba(242, 239, 230, 0.70)' : 'rgba(10, 10, 10, 0.55)';
        ctx.fillRect(pxB - 1.5, pyB - 1.5, 3, 3);
      }

      // Subtle center perimeter reticle
      const cx = w / 2;
      const cy = h / 2;
      const rw = Math.min(500, w - 32);
      const rh = Math.min(440, h - 120);
      ctx.strokeStyle = isDark ? 'rgba(242, 239, 230, 0.08)' : 'rgba(10, 10, 10, 0.08)';
      ctx.strokeRect(cx - rw / 2, cy - rh / 2, rw, rh);

      if (!reduceMotion) {
        rafId = window.requestAnimationFrame(tick);
      }
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.removeEventListener('resize', resize);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <>
      {/* Layer 1: Dot Matrix + Floating Ambient Orbs + Calm Center Vignette */}
      <div
        aria-hidden="true"
        className="dot-grid-bg pointer-events-none fixed inset-0 z-0 overflow-hidden"
      >
        <div className="cdna-orb-a absolute -left-24 -top-24 h-[420px] w-[420px] rounded-full bg-signal-orange/20 blur-3xl" />
        <div className="cdna-orb-b absolute -bottom-24 -right-24 h-[420px] w-[420px] rounded-full bg-light-background/10 blur-3xl dark:bg-light-background/12" />
        <div
          className="absolute inset-0 hidden dark:block"
          style={{
            background:
              'radial-gradient(circle at center, rgba(10,10,10,0.45) 0%, rgba(10,10,10,0.12) 55%, rgba(10,10,10,0.68) 100%)',
          }}
        />
      </div>

      {/* Layer 2: Opposing-Angle Data Bus Traces Canvas */}
      <canvas
        ref={canvasRef}
        aria-hidden="true"
        className="pointer-events-none fixed inset-0 z-0 h-full w-full"
      />

      {/* Layer 3: Peripheral Security Telemetry (4 Corners, desktop/tablet) */}
      <div
        aria-hidden="true"
        className="pointer-events-none fixed inset-0 z-0 hidden flex-col justify-between px-6 pb-12 pt-20 font-mono text-[11px] text-ink-muted/65 md:flex"
      >
        <div className="flex items-start justify-between">
          <div className="space-y-1">
            <div className="flex items-center gap-1.5 text-signal-orange/90">
              <span className="inline-block h-1.5 w-1.5 bg-signal-orange" />
              <span>SECURITY_HUB // TLS_1.3</span>
            </div>
            <div className="tabular-nums">HANDSHAKE: {HANDSHAKE_HASHES[hashIdx]}</div>
          </div>
          <div className="space-y-1 text-right">
            <div className="text-ink/75">SANDBOX: ISOLATED</div>
            <div>ENTROPY: 256-BIT</div>
          </div>
        </div>

        <div className="flex items-end justify-between">
          <div className="space-y-1">
            <div>NODE: CENTRAL-INDIA // C++17</div>
            <div className="tabular-nums text-signal-orange/80">
              KEY_EXCHANGE: {keyActive ? 'ACTIVE' : 'VERIFIED'}
            </div>
          </div>
          <div className="space-y-1 text-right">
            <div>AUTH_MODE: 06-KEY OTP</div>
            <div className="text-pass/80">CONTRAST LOCKED</div>
          </div>
        </div>
      </div>
    </>
  );
}
