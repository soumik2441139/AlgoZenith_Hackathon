import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  Brain,
  Code2,
  History,
  LayoutDashboard,
  Search,
  Settings,
  ShieldAlert,
  Terminal,
} from 'lucide-react';
import { api } from '../../services/api';

interface CommandItem {
  id: string;
  group: 'Navigation' | 'Recent Sessions';
  label: string;
  hint: string;
  to: string;
  icon: typeof LayoutDashboard;
}

const STATIC_ITEMS: CommandItem[] = [
  { id: 'landing', group: 'Navigation', label: '00. Landing Blueprint', hint: 'CodeDNA Architecture', to: '/landing', icon: LayoutDashboard },
  { id: 'overview', group: 'Navigation', label: '01. Overview Command Center', hint: 'Telemetry & Topology', to: '/', icon: LayoutDashboard },
  { id: 'workspace', group: 'Navigation', label: '02. Programmer Workspace', hint: 'Challenge a C++17 solution', to: '/workspace', icon: Code2 },
  { id: 'validation', group: 'Navigation', label: '03. Validation Investigation', hint: 'Counterexamples & Diff', to: '/validation', icon: Terminal },
  { id: 'setter', group: 'Navigation', label: '04. Mutation Lab', hint: 'Problem Setter Suite Audit', to: '/problem-setter', icon: ShieldAlert },
  { id: 'mistakes', group: 'Navigation', label: '05. Mistake Memory Graph', hint: 'Evidence-linked clusters', to: '/mistakes', icon: Brain },
  { id: 'history', group: 'Navigation', label: '06. Validation History', hint: 'Past sessions & audit log', to: '/history', icon: History },
  { id: 'settings', group: 'Navigation', label: '07. Settings & Status', hint: 'Providers, AI & integrations', to: '/settings', icon: Settings },
];

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
}

export function CommandPalette({ open, onClose }: CommandPaletteProps) {
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);

  // Fetch actual recent sessions when palette opens (reuses existing /history API)
  const { data: recentSessions = [] } = useQuery({
    queryKey: ['command-palette-sessions'],
    queryFn: () => api.getHistory(undefined, { limit: 12, offset: 0 }),
    enabled: open,
    staleTime: 15_000,
    retry: false,
  });

  const allItems = useMemo<CommandItem[]>(() => {
    const sessionItems: CommandItem[] = recentSessions.map((s) => ({
      id: `session:${s.session_id}`,
      group: 'Recent Sessions',
      label: `${s.problem_title} (${s.session_id})`,
      hint: `${s.mode.replace('_', ' ')} · ${s.verdict || s.workflow_status}`,
      to: `/history?session=${encodeURIComponent(s.session_id)}`,
      icon: Terminal,
    }));
    return [...STATIC_ITEMS, ...sessionItems];
  }, [recentSessions]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return allItems.slice(0, 10);
    return allItems.filter(
      (item) =>
        item.label.toLowerCase().includes(q) ||
        item.hint.toLowerCase().includes(q)
    );
  }, [query, allItems]);

  useEffect(() => {
    if (!open) {
      setQuery('');
      setActiveIndex(0);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveIndex((prev) => (filtered.length ? (prev + 1) % filtered.length : 0));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveIndex((prev) =>
          filtered.length ? (prev - 1 + filtered.length) % filtered.length : 0
        );
      } else if (e.key === 'Enter' && filtered[activeIndex]) {
        e.preventDefault();
        navigate(filtered[activeIndex].to);
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, filtered, activeIndex, navigate, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/75 px-4 pt-24 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-xl border border-border-strong bg-surface shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 border-b border-border px-3.5 py-2.5">
          <Search className="h-4 w-4 text-ink-subtle" />
          <input
            autoFocus
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            placeholder="Jump to page or search recent validation sessions..."
            className="w-full bg-transparent text-xs text-ink placeholder:text-ink-subtle focus:outline-none"
          />
          <kbd className="rounded border border-border bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-ink-subtle">
            ESC
          </kbd>
        </div>

        <ul className="max-h-80 overflow-y-auto p-1.5">
          {filtered.length === 0 ? (
            <li className="px-3 py-6 text-center text-xs text-ink-muted">
              No matching pages or sessions
            </li>
          ) : (
            filtered.map((item, idx) => {
              const Icon = item.icon;
              const isSelected = idx === activeIndex;
              const showHeader = idx === 0 || filtered[idx - 1].group !== item.group;
              return (
                <li key={item.id}>
                  {showHeader && (
                    <div className="px-3 pb-1 pt-2 font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-subtle">
                      {item.group}
                    </div>
                  )}
                  <button
                    type="button"
                    onMouseEnter={() => setActiveIndex(idx)}
                    onClick={() => {
                      navigate(item.to);
                      onClose();
                    }}
                    className={`flex w-full items-center justify-between gap-2 rounded-md px-3 py-2 text-left text-xs ${
                      isSelected
                        ? 'bg-hover text-ink'
                        : 'text-ink-muted hover:bg-hover/60 hover:text-ink'
                    }`}
                  >
                    <span className="flex min-w-0 items-center gap-2.5">
                      <Icon className={`h-4 w-4 shrink-0 ${isSelected ? 'text-engine' : 'text-ink-subtle'}`} />
                      <span className="truncate font-medium">{item.label}</span>
                    </span>
                    <span className="shrink-0 font-mono text-[10px] text-ink-subtle">{item.hint}</span>
                  </button>
                </li>
              );
            })
          )}
        </ul>
      </div>
    </div>
  );
}
