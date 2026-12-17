import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight } from 'lucide-react';
import type { DashboardSummary, ServicesStatus } from '../../types/contracts';

interface ComputeNode {
  id: string;
  label: string;
  sublabel: string;
  rx: number; // relative x [0..1]
  ry: number; // relative y [0..1]
  color: string;
  route: string;
  metricLabel: string;
  metricValue: string;
  description: string;
}

interface SignalEdge {
  from: string;
  to: string;
  color: string;
  phase: number;
}

interface ComputationalNetworkCanvasProps {
  summary: DashboardSummary;
  services?: ServicesStatus;
}

/**
 * Interactive computational laboratory network visualization.
 * Represents the actual CodeDNA pipeline (Source -> AI Reasoner / Test Gen -> C++17 Sandbox ->
 * Counterexample Shrinking -> Mistake Memory) with traveling signal pulses and hover/click inspection.
 */
export function ComputationalNetworkCanvas({
  summary,
  services,
}: ComputationalNetworkCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const pointerRef = useRef<{ x: number; y: number } | null>(null);
  const [selectedId, setSelectedId] = useState<string>('sandbox');
  const [hoveredId, setHoveredId] = useState<string | null>(null);

  const nodes = useMemo<ComputeNode[]>(() => {
    const aiMode = services?.ai_service.provider_mode || services?.ai_service.status || 'checking';
    const execProvider = services?.validation_engine.execution_provider || 'docker';
    const execStatus = services?.validation_engine.status || 'checking';

    return [
      {
        id: 'source',
        label: 'Source AST',
        sublabel: 'C++17 Input',
        rx: 0.13,
        ry: 0.52,
        color: '#52DDF5',
        route: '/workspace',
        metricLabel: 'Sessions Analyzed',
        metricValue: String(summary.total_sessions),
        description: 'Submitted C++17 solutions enter deterministic lexical & assumption analysis.',
      },
      {
        id: 'ai',
        label: 'AI Reasoner',
        sublabel: aiMode,
        rx: 0.34,
        ry: 0.22,
        color: '#8B7CFF',
        route: '/workspace',
        metricLabel: 'AI Service Mode',
        metricValue: aiMode,
        description: 'Hypothesizes hidden boundary, overflow, and complexity assumptions without overriding verdicts.',
      },
      {
        id: 'generator',
        label: 'Adversarial Gen',
        sublabel: 'FAST / THOROUGH',
        rx: 0.36,
        ry: 0.8,
        color: '#52DDF5',
        route: '/problem-setter',
        metricLabel: 'Tests Executed',
        metricValue: String(summary.total_tests_executed),
        description: 'Generates deduplicated boundary, overflow, duplicate-cluster, and mistake-guided inputs.',
      },
      {
        id: 'sandbox',
        label: 'C++17 Sandbox',
        sublabel: `${execProvider} · ${execStatus}`,
        rx: 0.61,
        ry: 0.48,
        color: execStatus === 'ok' ? '#22C55E' : '#52DDF5',
        route: '/settings',
        metricLabel: 'Execution Provider',
        metricValue: `${execProvider} (${execStatus})`,
        description: 'Isolated reference vs. candidate differential execution with strict timeout and output limits.',
      },
      {
        id: 'minimizer',
        label: 'Counterexamples',
        sublabel: 'Delta Shrinking',
        rx: 0.85,
        ry: 0.26,
        color: summary.verified_failures_discovered > 0 ? '#EF4444' : '#52DDF5',
        route: '/history',
        metricLabel: 'Verified Failures',
        metricValue: String(summary.verified_failures_discovered),
        description: 'Independently verified failing inputs reduced to minimal reproducible counterexamples.',
      },
      {
        id: 'memory',
        label: 'Mistake Memory',
        sublabel: 'Knowledge Graph',
        rx: 0.85,
        ry: 0.77,
        color: '#8B7CFF',
        route: '/mistakes',
        metricLabel: 'Mistake Categories',
        metricValue: String(summary.recurring_mistake_categories),
        description: 'Evidence-linked failure fingerprints feeding future adversarial strategy prioritization.',
      },
    ];
  }, [summary, services]);

  const edges = useMemo<SignalEdge[]>(
    () => [
      { from: 'source', to: 'ai', color: '#8B7CFF', phase: 0.0 },
      { from: 'source', to: 'generator', color: '#52DDF5', phase: 0.2 },
      { from: 'ai', to: 'generator', color: '#8B7CFF', phase: 0.35 },
      { from: 'ai', to: 'sandbox', color: '#8B7CFF', phase: 0.5 },
      { from: 'generator', to: 'sandbox', color: '#52DDF5', phase: 0.15 },
      { from: 'sandbox', to: 'minimizer', color: '#52DDF5', phase: 0.65 },
      { from: 'sandbox', to: 'memory', color: '#8B7CFF', phase: 0.8 },
      { from: 'minimizer', to: 'memory', color: '#EF4444', phase: 0.4 },
      { from: 'memory', to: 'generator', color: '#8B7CFF', phase: 0.9 },
    ],
    []
  );

  const activeNodeId = hoveredId || selectedId;
  const activeNode = nodes.find((n) => n.id === activeNodeId) || nodes[3];

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let animId = 0;
    let startTs = performance.now();

    const satellites = Array.from({ length: 18 }, (_, i) => ({
      parentIdx: i % nodes.length,
      angle: (i * 2.1) % (Math.PI * 2),
      orbit: 26 + (i % 3) * 10,
      speed: (i % 2 === 0 ? 1 : -1) * (0.25 + (i % 4) * 0.08),
    }));

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    const drawFrame = (now: number) => {
      const rect = canvas.getBoundingClientRect();
      const w = rect.width;
      const h = rect.height;
      const elapsed = prefersReducedMotion ? 0 : (now - startTs) / 1000;

      ctx.clearRect(0, 0, w, h);

      const posMap = new Map<string, { x: number; y: number; node: ComputeNode }>();
      for (const n of nodes) {
        posMap.set(n.id, { x: n.rx * w, y: n.ry * h, node: n });
      }

      // Draw curved signal paths + traveling pulses
      for (const e of edges) {
        const a = posMap.get(e.from);
        const b = posMap.get(e.to);
        if (!a || !b) continue;

        const isHighlighted = e.from === activeNodeId || e.to === activeNodeId;
        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2 - (e.from === 'memory' && e.to === 'generator' ? -28 : 16);

        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.quadraticCurveTo(mx, my, b.x, b.y);
        ctx.strokeStyle = isHighlighted ? `${e.color}99` : 'rgba(38, 55, 70, 0.72)';
        ctx.lineWidth = isHighlighted ? 1.8 : 1.05;
        ctx.stroke();

        // Traveling signal pulse along quadratic bezier
        if (!prefersReducedMotion) {
          const t = (elapsed * 0.32 + e.phase) % 1;
          const inv = 1 - t;
          const px = inv * inv * a.x + 2 * inv * t * mx + t * t * b.x;
          const py = inv * inv * a.y + 2 * inv * t * my + t * t * b.y;

          ctx.beginPath();
          ctx.arc(px, py, isHighlighted ? 3.2 : 2.1, 0, Math.PI * 2);
          ctx.fillStyle = e.color;
          ctx.shadowColor = e.color;
          ctx.shadowBlur = isHighlighted ? 10 : 5;
          ctx.fill();
          ctx.shadowBlur = 0;
        }
      }

      // Draw orbital satellite particles around hubs
      for (const sat of satellites) {
        const parent = nodes[sat.parentIdx];
        const p = posMap.get(parent.id);
        if (!p) continue;
        const ang = sat.angle + elapsed * sat.speed;
        let sx = p.x + Math.cos(ang) * sat.orbit;
        let sy = p.y + Math.sin(ang) * (sat.orbit * 0.72);

        if (pointerRef.current) {
          const dx = sx - pointerRef.current.x;
          const dy = sy - pointerRef.current.y;
          const d = Math.hypot(dx, dy);
          if (d < 70 && d > 1) {
            sx += (dx / d) * 6;
            sy += (dy / d) * 6;
          }
        }

        ctx.beginPath();
        ctx.arc(sx, sy, 1.4, 0, Math.PI * 2);
        ctx.fillStyle = `${parent.color}66`;
        ctx.fill();
      }

      // Draw computational hub nodes
      for (const n of nodes) {
        const p = posMap.get(n.id)!;
        const isActive = n.id === activeNodeId;

        // Outer ambient halo
        ctx.beginPath();
        ctx.arc(p.x, p.y, isActive ? 22 : 14, 0, Math.PI * 2);
        ctx.fillStyle = isActive ? `${n.color}24` : `${n.color}12`;
        ctx.fill();

        // Concentric technical ring
        ctx.beginPath();
        ctx.arc(p.x, p.y, isActive ? 14 : 10, 0, Math.PI * 2);
        ctx.strokeStyle = isActive ? n.color : `${n.color}66`;
        ctx.lineWidth = isActive ? 1.8 : 1;
        ctx.stroke();

        // Inner core
        ctx.beginPath();
        ctx.arc(p.x, p.y, isActive ? 6 : 4.5, 0, Math.PI * 2);
        ctx.fillStyle = n.color;
        ctx.fill();

        // Node label + sublabel
        ctx.textAlign = 'center';
        ctx.font = `${isActive ? '600 11px' : '500 10px'} "Space Grotesk", Inter, sans-serif`;
        ctx.fillStyle = isActive ? '#EDF5FA' : '#91A3B3';
        ctx.fillText(n.label, p.x, p.y - (isActive ? 20 : 15));

        ctx.font = '500 9px "JetBrains Mono", monospace';
        ctx.fillStyle = isActive ? n.color : '#607386';
        ctx.fillText(n.sublabel, p.x, p.y + (isActive ? 26 : 21));
      }

      if (!prefersReducedMotion) {
        animId = window.requestAnimationFrame(drawFrame);
      }
    };

    animId = window.requestAnimationFrame(drawFrame);
    return () => {
      window.cancelAnimationFrame(animId);
      window.removeEventListener('resize', resize);
    };
  }, [nodes, edges, activeNodeId]);

  const hitNode = (clientX: number, clientY: number): string | null => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    pointerRef.current = { x, y };
    for (const n of nodes) {
      if (Math.hypot(x - n.rx * rect.width, y - n.ry * rect.height) <= 26) {
        return n.id;
      }
    }
    return null;
  };

  return (
    <div className="flex flex-col">
      <div className="relative h-[250px] w-full sm:h-[280px]">
        <canvas
          ref={canvasRef}
          aria-label="Interactive CodeDNA Computational Intelligence Network"
          className="h-full w-full cursor-pointer"
          onMouseMove={(e) => setHoveredId(hitNode(e.clientX, e.clientY))}
          onMouseLeave={() => {
            pointerRef.current = null;
            setHoveredId(null);
          }}
          onClick={(e) => {
            const hit = hitNode(e.clientX, e.clientY);
            if (hit) setSelectedId(hit);
          }}
        />
      </div>

      {/* Connected Node Telemetry Inspector */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/70 bg-canvas/75 px-4 py-3 text-xs">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: activeNode.color }}
            />
            <span className="font-display font-semibold text-ink">{activeNode.label}</span>
            <span className="rounded border border-border bg-elevated px-2 py-0.5 font-mono text-[10px] text-engine">
              {activeNode.metricLabel}: {activeNode.metricValue}
            </span>
          </div>
          <p className="mt-1 text-[11px] text-ink-muted">{activeNode.description}</p>
        </div>
        <Link
          to={activeNode.route}
          className="ui-btn inline-flex shrink-0 items-center gap-1 rounded-md border border-engine/40 bg-engine/10 px-2.5 py-1.5 font-mono text-[10px] font-medium uppercase tracking-wider text-engine hover:bg-engine/20"
        >
          Inspect <ArrowUpRight className="h-3 w-3" />
        </Link>
      </div>
    </div>
  );
}
