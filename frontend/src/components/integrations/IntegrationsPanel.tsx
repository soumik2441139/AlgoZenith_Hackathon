import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Cloud,
  Code2,
  Download,
  ExternalLink,
  GitBranch,
  Link2,
  ShieldCheck,
  Unlink,
} from 'lucide-react';
import { api, formatErrorForDisplay } from '../../services/api';
import { Surface } from '../Badges';

function readinessTone(readiness: string): string {
  if (readiness === 'ready') return 'border-pass/40 bg-pass/10 text-pass';
  if (readiness === 'configured_awaiting_credentials') return 'border-warn/40 bg-warn/10 text-warn';
  return 'border-border-strong bg-elevated text-ink-muted';
}

export function IntegrationsPanel() {
  const queryClient = useQueryClient();
  const { data: integrationsData } = useQuery({
    queryKey: ['integrations-status'],
    queryFn: api.getIntegrationsStatus,
    retry: 1,
  });
  const { data: importsData } = useQuery({
    queryKey: ['imported-problems'],
    queryFn: api.listImportedProblems,
    retry: 1,
  });
  const { data: githubData } = useQuery({
    queryKey: ['github-status'],
    queryFn: api.getGitHubStatus,
    retry: 1,
  });

  const [importMode, setImportMode] = useState<'url' | 'companion'>('url');
  const [problemUrl, setProblemUrl] = useState('');
  const [problemTitle, setProblemTitle] = useState('');
  const [companionJson, setCompanionJson] = useState('');
  const [busy, setBusy] = useState(false);
  const [importFeedback, setImportFeedback] = useState<{
    kind: 'ok' | 'err';
    message: string;
  } | null>(null);

  const handleImportSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setImportFeedback(null);
    setBusy(true);
    try {
      if (importMode === 'url') {
        const res = await api.importExternalProblem({
          url: problemUrl.trim(),
          payload: {
            url: problemUrl.trim(),
            ...(problemTitle.trim() ? { title: problemTitle.trim() } : {}),
          },
        });
        setImportFeedback({
          kind: 'ok',
          message: `Problem "${res.import.title}" (${res.import.platform}) ${res.status} as ${res.import.problem_id}.`,
        });
        setProblemUrl('');
        setProblemTitle('');
      } else {
        let parsed: Record<string, unknown>;
        try {
          parsed = JSON.parse(companionJson);
        } catch {
          throw new Error('Competitive Companion payload must be valid JSON.');
        }
        const res = await api.importExternalProblem({
          platform: 'competitive_companion',
          payload: parsed,
        });
        setImportFeedback({
          kind: 'ok',
          message: `Imported "${res.import.title}" via Competitive Companion (${res.import.sample_count} official samples).`,
        });
        setCompanionJson('');
      }
      await queryClient.invalidateQueries({ queryKey: ['imported-problems'] });
      await queryClient.invalidateQueries({ queryKey: ['problems'] });
    } catch (err) {
      setImportFeedback({ kind: 'err', message: formatErrorForDisplay(err) });
    } finally {
      setBusy(false);
    }
  };

  const handleDisconnectGitHub = async () => {
    await api.disconnectGitHub();
    await queryClient.invalidateQueries({ queryKey: ['github-status'] });
  };

  const ghConn = githubData?.connection;
  const ghConnected = ghConn?.status === 'connected';

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold text-ink">External Ecosystem Integrations</h2>
        <p className="mt-1 text-xs text-ink-muted">
          Connect developer tools, import problems from supported competitive programming platforms, and inspect honest connector readiness.
        </p>
      </div>

      {/* Connected / Available Ecosystem Integrations */}
      <div className="grid gap-3 md:grid-cols-3">
        {(integrationsData?.integrations || []).map((item) => (
          <Surface
            key={item.integration_id}
            className="bg-light-surface/80 p-4 backdrop-blur-[1px] dark:bg-dark-surface/80"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2">
                {item.integration_id === 'github_readonly' ? (
                  <GitBranch className="h-4 w-4 text-engine" />
                ) : item.integration_id === 'azure_blob_storage' ? (
                  <Cloud className="h-4 w-4 text-ai" />
                ) : (
                  <Download className="h-4 w-4 text-pass" />
                )}
                <h3 className="text-xs font-semibold text-ink">{item.display_name}</h3>
              </div>
              <span
                className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${readinessTone(
                  item.readiness
                )}`}
              >
                {item.readiness.replace(/_/g, ' ')}
              </span>
            </div>
            <p className="mt-2 text-[11px] leading-relaxed text-ink-muted">{item.summary}</p>
            {item.missing_configuration.length > 0 && (
              <div className="mt-2 font-mono text-[10px] text-warn">
                Missing: {item.missing_configuration.join(', ')}
              </div>
            )}
            {item.integration_id === 'github_readonly' && (
              <div className="mt-3 flex items-center justify-between border-t border-border pt-2.5 text-[11px]">
                <span className="text-ink-subtle">
                  Account: {ghConnected ? ghConn?.external_username || 'Connected' : 'Not connected'}
                </span>
                {ghConnected ? (
                  <button
                    type="button"
                    onClick={handleDisconnectGitHub}
                    className="inline-flex items-center gap-1 text-fail hover:underline"
                  >
                    <Unlink className="h-3 w-3" /> Disconnect
                  </button>
                ) : (
                  <span className="inline-flex items-center gap-1 text-ink-subtle">
                    <ShieldCheck className="h-3 w-3" /> Read-only OAuth
                  </span>
                )}
              </div>
            )}
          </Surface>
        ))}
      </div>

      {/* Supported Competitive Programming Platforms */}
      {integrationsData?.platforms && integrationsData.platforms.length > 0 && (
        <Surface className="bg-light-surface/80 p-4 backdrop-blur-[1px] dark:bg-dark-surface/80">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
            Supported Competitive Programming Platforms
          </h3>
          <div className="mt-3 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            {integrationsData.platforms.map((p) => (
              <div
                key={p.platform_id}
                className="rounded-md border border-border bg-elevated/60 p-3 text-[11px]"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-ink">{p.display_name}</span>
                  <span className="font-mono text-[10px] text-pass">
                    {p.supports_direct_api_metadata ? 'API + CC' : 'URL + CC'}
                  </span>
                </div>
                <p className="mt-1.5 text-ink-subtle">{p.rate_limit_note}</p>
              </div>
            ))}
          </div>
        </Surface>
      )}

      {/* Import Problem Experience */}
      <Surface className="bg-light-surface/80 p-4 backdrop-blur-[1px] dark:bg-dark-surface/80">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-ink">Import External Problem</h3>
            <p className="mt-0.5 text-xs text-ink-muted">
              Paste a Codeforces, LeetCode, CodeChef, or AtCoder URL, or a Competitive Companion JSON payload. Zero scraping; zero code execution during import.
            </p>
          </div>
          <div className="inline-flex rounded-md border border-border bg-canvas p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setImportMode('url')}
              className={`rounded px-2.5 py-1 ${
                importMode === 'url' ? 'bg-elevated text-ink' : 'text-ink-muted'
              }`}
            >
              Problem URL
            </button>
            <button
              type="button"
              onClick={() => setImportMode('companion')}
              className={`rounded px-2.5 py-1 ${
                importMode === 'companion' ? 'bg-elevated text-ink' : 'text-ink-muted'
              }`}
            >
              Competitive Companion JSON
            </button>
          </div>
        </div>

        <form onSubmit={handleImportSubmit} className="mt-3 space-y-3">
          {importMode === 'url' ? (
            <div className="grid gap-3 md:grid-cols-2">
              <label className="block text-xs text-ink-muted">
                Supported Problem URL
                <div className="relative mt-1">
                  <Link2 className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-ink-subtle" />
                  <input
                    type="url"
                    required
                    value={problemUrl}
                    onChange={(e) => setProblemUrl(e.target.value)}
                    placeholder="https://codeforces.com/problemset/problem/4/A"
                    className="w-full rounded border border-border-strong bg-canvas py-1.5 pl-8 pr-2.5 text-xs text-ink"
                  />
                </div>
              </label>
              <label className="block text-xs text-ink-muted">
                Optional Custom Title
                <input
                  type="text"
                  value={problemTitle}
                  onChange={(e) => setProblemTitle(e.target.value)}
                  placeholder="Watermelon"
                  className="mt-1 w-full rounded border border-border-strong bg-canvas px-2.5 py-1.5 text-xs text-ink"
                />
              </label>
            </div>
          ) : (
            <label className="block text-xs text-ink-muted">
              Competitive Companion JSON Payload
              <textarea
                rows={4}
                required
                value={companionJson}
                onChange={(e) => setCompanionJson(e.target.value)}
                placeholder='{"name":"Watermelon","group":"Codeforces","url":"https://codeforces.com/problemset/problem/4/A","timeLimit":1000,"memoryLimit":64,"tests":[{"input":"8\n","output":"YES\n"}]}'
                className="mt-1 w-full rounded border border-border-strong bg-canvas p-2.5 font-mono text-[11px] text-ink"
              />
            </label>
          )}

          {importFeedback && (
            <div
              className={`rounded border px-3 py-2 text-xs ${
                importFeedback.kind === 'ok'
                  ? 'border-pass/40 bg-pass/10 text-pass'
                  : 'border-fail/40 bg-fail/10 text-fail'
              }`}
            >
              {importFeedback.message}
            </div>
          )}

          <button
            type="submit"
            disabled={busy}
            className="ui-btn inline-flex items-center gap-1.5 rounded-md border border-engine/50 bg-engine/15 px-3.5 py-1.5 text-xs font-medium text-engine hover:bg-engine/25 disabled:opacity-50"
          >
            <Download className="h-3.5 w-3.5" />
            {busy ? 'Importing...' : 'Import Problem'}
          </button>
        </form>
      </Surface>

      {/* Import History */}
      <Surface className="bg-light-surface/80 p-4 backdrop-blur-[1px] dark:bg-dark-surface/80">
        <h3 className="text-sm font-semibold text-ink">Imported Problems History</h3>
        {!importsData || importsData.imports.length === 0 ? (
          <p className="mt-2 text-xs text-ink-muted">
            No external problems imported yet. Import a problem above to open it directly in Programmer Workspace.
          </p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border text-[11px] uppercase tracking-wider text-ink-subtle">
                <tr>
                  <th className="py-2 pr-3">Platform</th>
                  <th className="py-2 pr-3">Title</th>
                  <th className="py-2 pr-3">Samples</th>
                  <th className="py-2 pr-3">Attribution</th>
                  <th className="py-2">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {importsData.imports.map((imp) => (
                  <tr key={imp.import_id} className="hover:bg-elevated/50">
                    <td className="py-2 pr-3 font-mono text-[11px] uppercase text-engine">
                      {imp.platform}
                    </td>
                    <td className="py-2 pr-3 text-ink">{imp.title}</td>
                    <td className="tabular-nums py-2 pr-3 font-mono text-ink-muted">
                      {imp.sample_count}
                    </td>
                    <td className="py-2 pr-3 text-ink-muted">
                      {imp.original_url ? (
                        <a
                          href={imp.original_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-engine hover:underline"
                        >
                          {imp.external_problem_id}
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      ) : (
                        imp.external_problem_id
                      )}
                    </td>
                    <td className="py-2">
                      <Link
                        to="/workspace"
                        className="inline-flex items-center gap-1 text-engine hover:underline"
                      >
                        <Code2 className="h-3.5 w-3.5" /> Open
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Surface>
    </div>
  );
}
