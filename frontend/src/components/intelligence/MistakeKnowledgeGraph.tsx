import { useEffect, useMemo, useRef, useState } from 'react';
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react';
import type { MistakeRecord } from '../../types/contracts';
import { formatCategory } from '../Badges';

interface GraphNode {
  id: string;
  label: string;
  kind: 'center' | 'category' | 'problem' | 'mistake';
  color: string;
  radius: number;
  x: number;
  y: number;
  categoryKey?: string;
  meta?: string;
}

interface GraphEdge {
  from: string;
  to: string;
  color: string;
}

interface MistakeKnowledgeGraphProps {
  mistakes: MistakeRecord[];
  selectedCategory: string;
  onSelectCategory: (category: string) => void;
}

/**
 * GitNexus-inspired interactive radial constellation graph built strictly from
 * real MistakeRecord relationships (Center -> Failure Categories -> Problems -> Fingerprints).
 * Never fabricates nodes or edges when data is empty.
 */
export function MistakeKnowledgeGraph({
  mistakes,
  selectedCategory,
  onSelectCategory,
}: MistakeKnowledgeGraphProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [hoveredNode, setHoveredNode] = useState<GraphNode | null>(null);

  const { nodes, edges } = useMemo(() => {
    if (mistakes.length === 0) return { nodes: [] as GraphNode[], edges: [] as GraphEdge[] };

    const builtNodes: GraphNode[] = [
      {
        id: 'root',
        label: 'Mistake Memory',
        kind: 'center',
        color: '#06B6D4',
        radius: 14,
        x: 0,
        y: 0,
        meta: `${mistakes.length} verified pattern(s)`,
      },
    ];
    const builtEdges: GraphEdge[] = [];

    const categories = Array.from(new Set(mistakes.map((m) => m.category)));
    const catAngleStep = (Math.PI * 2) / Math.max(1, categories.length);

    categories.forEach((cat, cIdx) => {
      const angle = cIdx * catAngleStep - Math.PI / 2;
      const catR = 96;
      const cx = Math.cos(angle) * catR;
      const cy = Math.sin(angle) * catR;
      const catId = `cat:${cat}`;
      const catMistakes = mistakes.filter((m) => m.category === cat);
      const totalRec = catMistakes.reduce((sum, m) => sum + m.recurrence_count, 0);

      builtNodes.push({
        id: catId,
        label: formatCategory(cat),
        kind: 'category',
        color: '#8B5CF6',
        radius: Math.min(13, 8 + Math.log2(totalRec + 1) * 2),
        x: cx,
        y: cy,
        categoryKey: cat,
        meta: `${catMistakes.length} fingerprint(s) · ${totalRec} recurrence(s)`,
      });
      builtEdges.push({ from: 'root', to: catId, color: 'rgba(139, 92, 246, 0.45)' });

      // Spread mistakes & problems along radial spokes around the category node
      const spread = Math.min(Math.PI * 0.75, Math.max(0.45, catAngleStep * 0.8));
      catMistakes.forEach((m, mIdx) => {
        const offset =
          catMistakes.length === 1
            ? 0
            : ((mIdx / (catMistakes.length - 1)) - 0.5) * spread;
        const mAngle = angle + offset;
        const mR = 178 + (mIdx % 2) * 22;
        const mx = Math.cos(mAngle) * mR;
        const my = Math.sin(mAngle) * mR;
        const mId = `m:${m.mistake_id}`;
        const statusColor =
          m.correction_status === 'resolved'
            ? '#22C55E'
            : m.correction_status === 'reoccurred'
            ? '#F59E0B'
            : '#EF4444';

        builtNodes.push({
          id: mId,
          label: m.problem_id,
          kind: 'mistake',
          color: statusColor,
          radius: 6.5,
          x: mx,
          y: my,
          categoryKey: cat,
          meta: `fp:${m.fingerprint.slice(0, 8)} · ${m.correction_status} · ×${m.recurrence_count}`,
        });
        builtEdges.push({ from: catId, to: mId, color: `${statusColor}66` });
      });
    });

    return { nodes: builtNodes, edges: builtEdges };
  }, [mistakes]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || nodes.length === 0) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const draw = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const cx = rect.width / 2;
      const cy = rect.height / 2;

      ctx.clearRect(0, 0, rect.width, rect.height);

      // Subtle concentric rings
      ctx.strokeStyle = 'rgba(38, 49, 66, 0.35)';
      ctx.lineWidth = 1;
      for (const r of [96, 185]) {
        ctx.beginPath();
        ctx.arc(cx, cy, r * zoom, 0, Math.PI * 2);
        ctx.stroke();
      }

      const byId = new Map(nodes.map((n) => [n.id, n]));

      // Draw edges
      for (const edge of edges) {
        const a = byId.get(edge.from);
        const b = byId.get(edge.to);
        if (!a || !b) continue;
        const dimmed =
          selectedCategory &&
          b.categoryKey &&
          b.categoryKey !== selectedCategory;
        ctx.strokeStyle = dimmed ? 'rgba(96, 109, 130, 0.14)' : edge.color;
        ctx.lineWidth = dimmed ? 1 : 1.5;
        ctx.beginPath();
        ctx.moveTo(cx + a.x * zoom, cy + a.y * zoom);
        ctx.lineTo(cx + b.x * zoom, cy + b.y * zoom);
        ctx.stroke();
      }

      // Draw nodes + labels
      for (const n of nodes) {
        const nx = cx + n.x * zoom;
        const ny = cy + n.y * zoom;
        const dimmed =
          selectedCategory &&
          n.kind !== 'center' &&
          n.categoryKey !== selectedCategory;
        const isHover = hoveredNode?.id === n.id;

        // Glow halo
        if (!dimmed) {
          ctx.beginPath();
          ctx.arc(nx, ny, (n.radius + (isHover ? 7 : 4)) * zoom, 0, Math.PI * 2);
          ctx.fillStyle = `${n.color}22`;
          ctx.fill();
        }

        // Core node
        ctx.beginPath();
        ctx.arc(nx, ny, n.radius * zoom, 0, Math.PI * 2);
        ctx.fillStyle = dimmed ? '#303C52' : n.color;
        ctx.fill();
        ctx.strokeStyle = isHover ? '#E7EDF6' : '#090C11';
        ctx.lineWidth = isHover ? 2 : 1.5;
        ctx.stroke();

        // Label
        if (n.kind !== 'mistake' || isHover || zoom >= 1.15) {
          ctx.font = `${n.kind === 'center' ? '600 11px' : '500 10px'} "JetBrains Mono", monospace`;
          ctx.fillStyle = dimmed ? 'rgba(142, 155, 176, 0.35)' : '#E7EDF6';
          ctx.textAlign = 'center';
          ctx.fillText(n.label, nx, ny - n.radius * zoom - 6);
        }
      }
    };

    draw();
    window.addEventListener('resize', draw);
    return () => window.removeEventListener('resize', draw);
  }, [nodes, edges, zoom, selectedCategory, hoveredNode]);

  const hitTest = (clientX: number, clientY: number): GraphNode | null => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    for (const n of nodes) {
      const nx = cx + n.x * zoom;
      const ny = cy + n.y * zoom;
      if (Math.hypot(x - nx, y - ny) <= (n.radius + 8) * zoom) {
        return n;
      }
    }
    return null;
  };

  if (mistakes.length === 0) return null;

  return (
    <div className="relative overflow-hidden rounded-xl border border-border-strong bg-canvas">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface/80 px-4 py-2.5 text-xs">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-ink">Mistake Knowledge Graph</span>
          <span className="rounded border border-ai/30 bg-ai/10 px-2 py-0.5 font-mono text-[10px] text-ai">
            {nodes.length} nodes · {edges.length} edges
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          {selectedCategory && (
            <button
              type="button"
              onClick={() => onSelectCategory('')}
              className="rounded border border-engine/40 bg-engine/10 px-2 py-0.5 font-mono text-[10px] text-engine hover:bg-engine/20"
            >
              Clear: {formatCategory(selectedCategory)}
            </button>
          )}
          <button
            type="button"
            title="Zoom out"
            onClick={() => setZoom((z) => Math.max(0.7, Number((z - 0.15).toFixed(2))))}
            className="rounded border border-border bg-elevated p-1 text-ink-muted hover:text-ink"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title="Reset zoom"
            onClick={() => setZoom(1)}
            className="rounded border border-border bg-elevated p-1 text-ink-muted hover:text-ink"
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title="Zoom in"
            onClick={() => setZoom((z) => Math.min(1.6, Number((z + 0.15).toFixed(2))))}
            className="rounded border border-border bg-elevated p-1 text-ink-muted hover:text-ink"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <div className="relative h-[320px] w-full">
        <canvas
          ref={canvasRef}
          className="h-full w-full cursor-pointer"
          onMouseMove={(e) => setHoveredNode(hitTest(e.clientX, e.clientY))}
          onMouseLeave={() => setHoveredNode(null)}
          onClick={(e) => {
            const hit = hitTest(e.clientX, e.clientY);
            if (!hit) return;
            if (hit.kind === 'center') onSelectCategory('');
            else if (hit.categoryKey) {
              onSelectCategory(hit.categoryKey === selectedCategory ? '' : hit.categoryKey);
            }
          }}
        />

        {hoveredNode && (
          <div className="pointer-events-none absolute bottom-3 left-3 rounded-md border border-border-strong bg-surface/95 px-3 py-2 text-xs shadow-lg">
            <div className="font-semibold text-ink">{hoveredNode.label}</div>
            {hoveredNode.meta && (
              <div className="mt-0.5 font-mono text-[10px] text-ink-muted">{hoveredNode.meta}</div>
            )}
          </div>
        )}

        <div className="pointer-events-none absolute bottom-3 right-3 flex items-center gap-3 rounded-md border border-border bg-surface/85 px-2.5 py-1 font-mono text-[10px] text-ink-subtle">
          <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-ai" /> Category</span>
          <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-fail" /> Unresolved</span>
          <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-pass" /> Resolved</span>
        </div>
      </div>
    </div>
  );
}
