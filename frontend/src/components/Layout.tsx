import type { ReactNode } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  Activity,
  Brain,
  Code2,
  Cpu,
  Dna,
  History,
  LayoutDashboard,
  Settings,
  ShieldAlert,
} from 'lucide-react';
import { api } from '../services/api';

const NAV_ITEMS = [
  { to: '/', label: 'Overview', icon: LayoutDashboard },
  { to: '/workspace', label: 'Programmer Workspace', icon: Code2 },
  { to: '/problem-setter', label: 'Problem Setter', icon: ShieldAlert },
  { to: '/mistakes', label: 'Mistake Memory', icon: Brain },
  { to: '/history', label: 'Validation History', icon: History },
  { to: '/settings', label: 'Settings & Status', icon: Settings },
];

const TITLES: Record<string, string> = {
  '/': 'Overview',
  '/workspace': 'Programmer Workspace',
  '/problem-setter': 'Problem Setter Workspace',
  '/mistakes': 'Persistent Mistake Memory',
  '/history': 'Validation History',
  '/settings': 'Settings & Service Status',
};

function StatusDot({ status, mode, label }: { status?: string; mode?: string; label: string }) {
  const isOk = status === 'ok';
  const dotColor = !isOk ? 'bg-fail' : mode === 'mock' ? 'bg-warn' : 'bg-pass';
  return (
    <div
      className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2.5 py-1 text-xs"
      title={`${label}: ${status || 'checking'} (${mode || 'unknown'})`}
    >
      <span className={`h-2 w-2 rounded-full ${dotColor}`} />
      <span className="text-ink-muted">{label}</span>
      <span className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
        {!isOk ? 'OFF' : mode === 'mock' ? 'MOCK' : 'LIVE'}
      </span>
    </div>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const location = useLocation();
  const { data: status } = useQuery({
    queryKey: ['services-status'],
    queryFn: api.getServicesStatus,
    refetchInterval: 15000,
    retry: 1,
  });

  const title = TITLES[location.pathname] || 'CodeDNA';

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      {/* Sidebar */}
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-border bg-surface lg:flex">
        <div className="flex h-14 items-center gap-2.5 border-b border-border px-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-md border border-engine/40 bg-engine/10 text-engine">
            <Dna className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight text-ink">CodeDNA</div>
            <div className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
              Adversarial Lab
            </div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3" aria-label="Main navigation">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                `ui-btn flex items-center gap-2.5 rounded-md px-3 py-2 text-xs font-medium ${
                  isActive
                    ? 'border border-border-strong bg-elevated text-ink'
                    : 'border border-transparent text-ink-muted hover:bg-elevated/60 hover:text-ink'
                }`
              }
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="border-t border-border p-3 text-[11px] text-ink-subtle">
          <div className="flex items-center gap-1.5 font-medium text-ink-muted">
            <Cpu className="h-3.5 w-3.5 text-engine" />
            <span>AI hypothesizes.</span>
          </div>
          <div className="mt-0.5 pl-5">Engine verifies. You learn.</div>
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b border-border bg-surface/95 px-4 backdrop-blur-sm lg:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-7 w-7 items-center justify-center rounded-md border border-engine/40 bg-engine/10 text-engine lg:hidden">
              <Dna className="h-3.5 w-3.5" />
            </div>
            <h1 className="text-sm font-semibold tracking-tight text-ink">{title}</h1>
          </div>

          <div className="flex items-center gap-2 overflow-x-auto">
            <StatusDot
              label="AI"
              status={status?.ai_service.status}
              mode={status?.ai_service.mode}
            />
            <StatusDot
              label="Engine"
              status={status?.validation_engine.status}
              mode={status?.validation_engine.mode}
            />
            <div className="hidden items-center gap-1.5 rounded-md border border-border bg-elevated px-2.5 py-1 text-xs text-ink-muted sm:flex">
              <Activity className="h-3.5 w-3.5 text-pass" />
              <span className="font-mono text-[10px]">C++17</span>
            </div>
          </div>
        </header>

        {/* Mobile quick nav */}
        <nav className="flex gap-1 overflow-x-auto border-b border-border bg-surface px-3 py-2 lg:hidden">
          {NAV_ITEMS.map(({ to, label }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                `shrink-0 rounded-md px-2.5 py-1 text-xs font-medium ${
                  isActive ? 'bg-elevated text-ink' : 'text-ink-muted'
                }`
              }
            >
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="border-b border-border/60 bg-surface/60 px-4 py-1.5 text-[11px] text-ink-subtle lg:px-6">
          Demo environment: history and Mistake Memory are scoped to your browser session. Please avoid pasting private or proprietary code.
        </div>

        <main className="flex-1 p-4 lg:p-6">{children}</main>
      </div>
    </div>
  );
}
