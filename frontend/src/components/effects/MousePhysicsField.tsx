import { useEffect, useRef } from 'react';

interface GridNode {
  ox: number;
  oy: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
}

/**
 * Stitch Interactive Mouse Physics Field (from updated Landing, Overview, and Programmer Workspace).
 * Renders a spring-driven background node lattice that deflects around the pointer with
 * Signal Orange connecting edges and a subtle crosshair coordinate HUD.
 */
export function MousePhysicsField() {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    if (
      typeof window === 'undefined' ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches ||
      window.matchMedia('(pointer: coarse)').matches
    ) {
      return;
    }

    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let w = 0;
    let h = 0;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const spacing = 48;
    let nodes: GridNode[] = [];
    const pointer = { x: -999, y: -999, active: false };
    const hud = { x: 0, y: 0 };
    let rafId = 0;

    const rebuildGrid = () => {
      w = window.innerWidth;
      h = window.innerHeight;
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      nodes = [];
      const cols = Math.ceil(w / spacing) + 1;
      const rows = Math.ceil(h / spacing) + 1;
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const ox = c * spacing;
          const oy = r * spacing;
          nodes.push({ ox, oy, x: ox, y: oy, vx: 0, vy: 0 });
        }
      }
    };

    const onMove = (e: MouseEvent) => {
      pointer.x = e.clientX;
      pointer.y = e.clientY;
      if (!pointer.active) {
        hud.x = pointer.x;
        hud.y = pointer.y;
      }
      pointer.active = true;
    };
    const onLeave = () => {
      pointer.active = false;
    };

    rebuildGrid();
    window.addEventListener('resize', rebuildGrid);
    window.addEventListener('mousemove', onMove, { passive: true });
    window.addEventListener('mouseleave', onLeave);

    const render = () => {
      ctx.clearRect(0, 0, w, h);
      const isDark = document.documentElement.classList.contains('dark');
      const radius = 160;
      const k = 0.085;
      const damp = 0.84;
      hud.x += (pointer.x - hud.x) * 0.16;
      hud.y += (pointer.y - hud.y) * 0.16;

      const near: GridNode[] = [];
      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        if (pointer.active) {
          const dx = n.x - pointer.x;
          const dy = n.y - pointer.y;
          const dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < radius && dist > 0.01) {
            const force = (1 - dist / radius) * 2.3;
            n.vx += (dx / dist) * force + (-dy / dist) * force * 0.35;
            n.vy += (dy / dist) * force + (dx / dist) * force * 0.35;
          }
        }
        n.vx = (n.vx + (n.ox - n.x) * k) * damp;
        n.vy = (n.vy + (n.oy - n.y) * k) * damp;
        n.x += n.vx;
        n.y += n.vy;

        const disp = Math.abs(n.x - n.ox) + Math.abs(n.y - n.oy);
        if (disp > 0.35) {
          near.push(n);
          ctx.fillStyle = `rgba(234, 88, 12, ${Math.min(0.6, disp * 0.045).toFixed(3)})`;
          ctx.fillRect(n.x - 1.5, n.y - 1.5, 3, 3);
        }
      }

      ctx.lineWidth = 1;
      for (let i = 0; i < near.length; i++) {
        const a = near[i];
        for (let j = i + 1; j < near.length; j++) {
          const b = near[j];
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const d2 = dx * dx + dy * dy;
          if (d2 < 3600) {
            const alpha = (1 - d2 / 3600) * 0.3;
            ctx.strokeStyle = isDark
              ? `rgba(234, 88, 12, ${alpha.toFixed(3)})`
              : `rgba(10, 10, 10, ${(alpha * 0.7).toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }

      if (pointer.active && hud.x > 0 && hud.y > 0) {
        ctx.strokeStyle = 'rgba(234, 88, 12, 0.5)';
        ctx.lineWidth = 1;
        const r = 13;
        ctx.beginPath();
        ctx.moveTo(hud.x - r, hud.y - r + 5);
        ctx.lineTo(hud.x - r, hud.y - r);
        ctx.lineTo(hud.x - r + 5, hud.y - r);
        ctx.moveTo(hud.x + r - 5, hud.y - r);
        ctx.lineTo(hud.x + r, hud.y - r);
        ctx.lineTo(hud.x + r, hud.y - r + 5);
        ctx.moveTo(hud.x - r, hud.y + r - 5);
        ctx.lineTo(hud.x - r, hud.y + r);
        ctx.lineTo(hud.x - r + 5, hud.y + r);
        ctx.moveTo(hud.x + r - 5, hud.y + r);
        ctx.lineTo(hud.x + r, hud.y + r);
        ctx.lineTo(hud.x + r, hud.y + r - 5);
        ctx.stroke();

        ctx.font = '10px "JetBrains Mono", monospace';
        ctx.fillStyle = isDark ? 'rgba(242, 239, 230, 0.45)' : 'rgba(10, 10, 10, 0.45)';
        ctx.fillText(`X:${Math.round(hud.x)} Y:${Math.round(hud.y)}`, hud.x + 17, hud.y - 9);
      }

      rafId = window.requestAnimationFrame(render);
    };

    rafId = window.requestAnimationFrame(render);
    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener('resize', rebuildGrid);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseleave', onLeave);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-0 h-full w-full"
    />
  );
}
