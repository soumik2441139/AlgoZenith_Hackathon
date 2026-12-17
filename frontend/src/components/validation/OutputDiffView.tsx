import { useState } from 'react';
import { Check, Copy } from 'lucide-react';

interface OutputDiffViewProps {
  expected?: string | null;
  actual?: string | null;
}

/**
 * Sentry-style side-by-side Expected vs Observed Output diff viewer.
 * Highlights only the differing lines so mismatches stand out immediately.
 */
export function OutputDiffView({ expected, actual }: OutputDiffViewProps) {
  const [copied, setCopied] = useState<'exp' | 'act' | null>(null);
  const expText = expected ?? '';
  const actText = actual ?? '';
  const expLines = expText.split('\n');
  const actLines = actText.split('\n');
  const maxLines = Math.max(expLines.length, actLines.length, 1);

  const copy = (which: 'exp' | 'act', val: string) => {
    navigator.clipboard.writeText(val);
    setCopied(which);
    setTimeout(() => setCopied(null), 1300);
  };

  return (
    <div className="grid gap-3 md:grid-cols-2">
      {/* Expected Output */}
      <div className="overflow-hidden rounded-md border border-border bg-canvas">
        <div className="flex items-center justify-between border-b border-border-subtle bg-surface-subtle px-3 py-1.5">
          <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-pass">
            Expected Output (Reference)
          </span>
          <button
            type="button"
            onClick={() => copy('exp', expText)}
            className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-muted hover:text-ink"
          >
            {copied === 'exp' ? <Check className="h-3 w-3 text-pass" /> : <Copy className="h-3 w-3" />}
            {copied === 'exp' ? 'Copied' : 'Copy'}
          </button>
        </div>
        <div className="max-h-52 overflow-auto font-mono text-[11px]">
          {expected == null ? (
            <div className="px-3 py-2 text-ink-subtle">— unavailable —</div>
          ) : (
            Array.from({ length: maxLines }, (_, i) => {
              const eLine = expLines[i];
              const aLine = actLines[i];
              const differs = eLine !== aLine;
              return (
                <div
                  key={`e-${i}`}
                  className={`flex px-2 py-0.5 ${
                    differs ? 'bg-pass/12 text-pass' : 'text-ink-muted'
                  }`}
                >
                  <span className="tabular-nums w-7 shrink-0 select-none pr-2 text-right text-[10px] text-ink-subtle">
                    {i + 1}
                  </span>
                  <span className="whitespace-pre-wrap break-all">{eLine ?? ''}</span>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Observed Output */}
      <div className="overflow-hidden rounded-md border border-border bg-canvas">
        <div className="flex items-center justify-between border-b border-border-subtle bg-surface-subtle px-3 py-1.5">
          <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-fail">
            Observed Output (Candidate)
          </span>
          <button
            type="button"
            onClick={() => copy('act', actText)}
            className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-muted hover:text-ink"
          >
            {copied === 'act' ? <Check className="h-3 w-3 text-pass" /> : <Copy className="h-3 w-3" />}
            {copied === 'act' ? 'Copied' : 'Copy'}
          </button>
        </div>
        <div className="max-h-52 overflow-auto font-mono text-[11px]">
          {actual == null ? (
            <div className="px-3 py-2 text-ink-subtle">— unavailable —</div>
          ) : (
            Array.from({ length: maxLines }, (_, i) => {
              const eLine = expLines[i];
              const aLine = actLines[i];
              const differs = eLine !== aLine;
              return (
                <div
                  key={`a-${i}`}
                  className={`flex px-2 py-0.5 ${
                    differs ? 'bg-fail/15 text-fail' : 'text-ink-muted'
                  }`}
                >
                  <span className="tabular-nums w-7 shrink-0 select-none pr-2 text-right text-[10px] text-ink-subtle">
                    {i + 1}
                  </span>
                  <span className="whitespace-pre-wrap break-all">{aLine ?? ''}</span>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
