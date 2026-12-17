import { useEffect, useRef } from 'react';

interface AsciiWaterCanvasProps {
  enabled: boolean;
}

const ASCII_CHARS = ' .,:;|!ilIwWMB#@';
const CELL_W = 8;
const CELL_H = 14;
const WAVE_SPEED = 0.38;
const DAMPING = 0.945;
const SURFACE_TENSION = 0.92;
const REFRACTION = 1.35;

/**
 * Interactive ASCII Water Ripple Canvas ported directly from Stitch screen
 * `CodeDNA — Settings & Status` (`node_3927379665962776033`).
 * Renders concentric wave interference with Signal Orange (#EA580C) caustics,
 * responds to pointer movement & clicks, syncs with Light/Dark mode, and respects
 * prefers-reduced-motion.
 */
export function AsciiWaterCanvas({ enabled }: AsciiWaterCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let cols = 0;
    let rows = 0;
    let dpr = 1;
    let waveCurrent = new Float32Array(0);
    let waveVelocity = new Float32Array(0);
    let baseGrid = new Float32Array(0);
    let animId = 0;
    const mouse = { x: -1, y: -1, prevX: -1, prevY: -1, down: false };

    const addRipple = (
      col: number,
      row: number,
      strength: number,
      radius: number,
      ringMode: boolean
    ) => {
      for (let dy = -radius; dy <= radius; dy++) {
        for (let dx = -radius; dx <= radius; dx++) {
          const c = col + dx;
          const r = row + dy;
          if (c < 1 || c >= cols - 1 || r < 1 || r >= rows - 1) continue;
          const dist = Math.sqrt(dx * dx + dy * dy);
          if (dist <= radius) {
            const idx = r * cols + c;
            if (ringMode) {
              const n = dist / radius;
              waveCurrent[idx] += strength * Math.sin(n * Math.PI) * Math.exp(-n * 0.5);
            } else {
              const sigma = radius * 0.42;
              waveCurrent[idx] += strength * Math.exp(-(dist * dist) / (2 * sigma * sigma));
            }
          }
        }
      }
    };

    const resize = () => {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = window.innerWidth || document.documentElement.clientWidth;
      const h = window.innerHeight || document.documentElement.clientHeight;
      canvas.width = Math.max(1, Math.floor(w * dpr));
      canvas.height = Math.max(1, Math.floor(h * dpr));
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;

      cols = Math.max(1, Math.floor(w / CELL_W));
      rows = Math.max(1, Math.floor(h / CELL_H));
      const total = cols * rows;
      waveCurrent = new Float32Array(total);
      waveVelocity = new Float32Array(total);
      baseGrid = new Float32Array(total);

      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const idx = r * cols + c;
          const isGridNode = c % 3 === 0 && r % 2 === 0 ? 0.14 : 0.03;
          const harmonic = 0.04 * Math.sin(c * 0.18 + r * 0.24);
          baseGrid[idx] = Math.max(0.02, isGridNode + harmonic);
        }
      }

      addRipple(Math.floor(cols * 0.42), Math.floor(rows * 0.68), 16, 6, true);
      addRipple(Math.floor(cols * 0.76), Math.floor(rows * 0.76), 12, 5, true);
      addRipple(Math.floor(cols * 0.2), Math.floor(rows * 0.72), 11, 5, true);
    };

    const propagate = () => {
      const next = new Float32Array(waveCurrent.length);
      const THRESHOLD = 0.001;
      for (let r = 1; r < rows - 1; r++) {
        for (let c = 1; c < cols - 1; c++) {
          const idx = r * cols + c;
          const laplacian =
            waveCurrent[idx - 1] +
            waveCurrent[idx + 1] +
            waveCurrent[idx - cols] +
            waveCurrent[idx + cols] -
            4 * waveCurrent[idx];
          let v = (waveVelocity[idx] + laplacian * WAVE_SPEED) * DAMPING;
          let d = waveCurrent[idx] + v;
          if (Math.abs(d) > 22) {
            d *= SURFACE_TENSION;
            v *= SURFACE_TENSION * 0.9;
          }
          if (Math.abs(v) < THRESHOLD && Math.abs(d) < THRESHOLD) {
            v = 0;
            d = 0;
          }
          waveVelocity[idx] = v;
          next[idx] = d;
        }
      }
      waveCurrent = next;
    };

    const renderFrame = () => {
      const isDark = document.documentElement.classList.contains('dark');
      ctx.fillStyle = isDark ? '#0F0F0F' : '#F2EFE6';
      ctx.fillRect(0, 0, canvas.width, canvas.height);

      ctx.font = `${10 * dpr}px "JetBrains Mono", monospace`;
      ctx.textBaseline = 'middle';

      const inkR = isDark ? 242 : 10;
      const inkG = isDark ? 239 : 10;
      const inkB = isDark ? 230 : 10;
      const sigR = 234;
      const sigG = 88;
      const sigB = 12;

      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const idx = r * cols + c;
          const wave = waveCurrent[idx];
          let gradX = 0;
          let gradY = 0;
          if (c > 0 && c < cols - 1) gradX = waveCurrent[idx + 1] - waveCurrent[idx - 1];
          if (r > 0 && r < rows - 1) gradY = waveCurrent[idx + cols] - waveCurrent[idx - cols];

          const srcC = Math.max(0, Math.min(cols - 1, Math.round(c - gradX * REFRACTION)));
          const srcR = Math.max(0, Math.min(rows - 1, Math.round(r - gradY * REFRACTION)));
          const baseVal = baseGrid[srcR * cols + srcC] || 0.04;

          let caustic = 0;
          if (c > 0 && c < cols - 1 && r > 0 && r < rows - 1) {
            const lap =
              waveCurrent[idx - 1] +
              waveCurrent[idx + 1] +
              waveCurrent[idx - cols] +
              waveCurrent[idx + cols] -
              4 * wave;
            caustic = Math.max(0, -lap * 0.065);
          }

          const waveIntensity = Math.abs(wave);
          const energy = Math.min(1, waveIntensity * 0.06 + caustic * 1.4);
          const combined = Math.min(1, baseVal + energy * 0.85);
          const charIdx = Math.floor(combined * (ASCII_CHARS.length - 1));
          const ch = ASCII_CHARS[charIdx];
          if (!ch || ch === ' ') continue;

          const orangeMix = Math.min(
            1,
            caustic * 2.2 + Math.max(0, waveIntensity - 1.2) * 0.08
          );
          const rCol = Math.round(inkR + (sigR - inkR) * orangeMix);
          const gCol = Math.round(inkG + (sigG - inkG) * orangeMix);
          const bCol = Math.round(inkB + (sigB - inkB) * orangeMix);

          const baseAlpha = isDark ? 0.2 : 0.14;
          const alpha = Math.min(isDark ? 0.85 : 0.75, baseAlpha + energy * 0.58);

          ctx.fillStyle = `rgba(${rCol}, ${gCol}, ${bCol}, ${alpha.toFixed(3)})`;
          const drawX = (c * CELL_W + gradX * 0.45) * dpr;
          const drawY = (r * CELL_H + CELL_H * 0.5 + gradY * 0.3) * dpr;
          ctx.fillText(ch, drawX, drawY);
        }
      }
    };

    const tick = () => {
      if (!enabledRef.current) return;
      if (mouse.x >= 0 && mouse.y >= 0) {
        const c = Math.floor(mouse.x / CELL_W);
        const r = Math.floor(mouse.y / CELL_H);
        if (c > 0 && c < cols - 1 && r > 0 && r < rows - 1) {
          const dx = mouse.x - mouse.prevX;
          const dy = mouse.y - mouse.prevY;
          const speed = Math.sqrt(dx * dx + dy * dy);
          const strength = mouse.down
            ? Math.min(speed * 0.42, 14)
            : Math.min(speed * 0.15, 5.5);
          if (strength > 0.3) {
            addRipple(c, r, strength, mouse.down ? 5 : 3, false);
          }
        }
        mouse.prevX = mouse.x;
        mouse.prevY = mouse.y;
      }
      propagate();
      renderFrame();
      animId = window.requestAnimationFrame(tick);
    };

    const onMouseMove = (e: MouseEvent) => {
      mouse.x = e.clientX;
      mouse.y = e.clientY;
      if (mouse.prevX < 0) {
        mouse.prevX = mouse.x;
        mouse.prevY = mouse.y;
      }
    };

    const onMouseLeave = () => {
      mouse.x = -1;
      mouse.y = -1;
      mouse.prevX = -1;
      mouse.prevY = -1;
      mouse.down = false;
    };

    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && target.closest('button, input, select, a, label, textarea')) return;
      mouse.down = true;
      const c = Math.floor(e.clientX / CELL_W);
      const r = Math.floor(e.clientY / CELL_H);
      addRipple(c, r, 18, 5, false);
      window.setTimeout(() => addRipple(c, r, -7, 8, true), 70);
    };

    const onMouseUp = () => {
      mouse.down = false;
    };

    const onResize = () => {
      resize();
      renderFrame();
    };

    const themeObserver = new MutationObserver(() => {
      renderFrame();
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class'],
    });

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseleave', onMouseLeave);
    document.addEventListener('mousedown', onMouseDown);
    window.addEventListener('mouseup', onMouseUp);
    window.addEventListener('resize', onResize);

    const pulseInterval = window.setInterval(() => {
      if (!enabledRef.current || cols < 10 || rows < 10) return;
      const rc = Math.floor(cols * (0.15 + Math.random() * 0.72));
      const rr = Math.floor(rows * (0.12 + Math.random() * 0.78));
      addRipple(rc, rr, 11, 5, true);
    }, 3200);

    resize();
    for (let i = 0; i < 12; i++) propagate();
    renderFrame();
    if (enabledRef.current) {
      animId = window.requestAnimationFrame(tick);
    }

    return () => {
      window.cancelAnimationFrame(animId);
      window.clearInterval(pulseInterval);
      themeObserver.disconnect();
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseleave', onMouseLeave);
      document.removeEventListener('mousedown', onMouseDown);
      window.removeEventListener('mouseup', onMouseUp);
      window.removeEventListener('resize', onResize);
    };
  }, [enabled]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-0 h-full w-full"
    />
  );
}
