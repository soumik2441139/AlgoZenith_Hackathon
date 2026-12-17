import { useQuery } from '@tanstack/react-query';
import { API_BASE } from '../services/api';

/** Public status surface: only the intentionally public minimal backend health endpoint. */
export function PublicStatusPage() {
  const { data, isPending } = useQuery({
    queryKey: ['public-health'],
    queryFn: async () => {
      const response = await fetch(`${API_BASE}/health`, { cache: 'no-store' });
      return response.ok;
    },
    refetchInterval: 60_000,
    retry: 1,
  });
  const state = isPending ? 'CHECKING' : data ? 'OPERATIONAL' : 'UNAVAILABLE';
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas p-6 font-mono text-ink">
      <section className="w-full max-w-lg border-2 border-light-outline bg-surface p-8 dark:border-dark-outline">
        <p className="text-xs uppercase tracking-widest text-signal-orange">CODEDNA.SYS // STATUS</p>
        <h1 className="mt-4 text-2xl font-bold">Service status: {state}</h1>
        <p className="mt-4 text-sm text-ink-muted">Public health check for the CodeDNA application.</p>
        <a href="https://codedna.in/" className="mt-8 inline-block text-sm text-signal-orange">← Landing page</a>
      </section>
    </main>
  );
}
