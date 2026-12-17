import { useState } from 'react';
import { ArrowRight, Check, Copy, Shrink } from 'lucide-react';
import type { Counterexample } from '../../types/contracts';

interface CounterexampleReductionCardProps {
  originalInput: string;
  counterexample?: Counterexample | null;
}

export function CounterexampleReductionCard({
  originalInput,
  counterexample,
}: CounterexampleReductionCardProps) {
  const [copied, setCopied] = useState<'orig' | 'min' | null>(null);

  const orig = counterexample?.original_input || originalInput;
  const reduced = counterexample?.reduced_input || null;
  const origLen = orig.length;
  const reducedLen = reduced ? reduced.length : origLen;
  const didShrink = Boolean(reduced && reduced !== orig && reducedLen < origLen);

  const copyText = (which: 'orig' | 'min', text: string) => {
    navigator.clipboard.writeText(text);
    setCopied(which);
    setTimeout(() => setCopied(null), 1400);
  };

  return (
    <div className="rounded-lg border border-engine/30 bg-gradient-to-br from-surface via-canvas to-elevated/60 p-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2.5">
        <div className="flex items-center gap-2">
          <Shrink className="h-4 w-4 text-engine" />
          <span className="font-semibold text-ink">Counterexample Reduction</span>
        </div>
        <div className="tabular-nums flex flex-wrap items-center gap-2 font-mono text-[10px]">
          <span
            className={`rounded border px-2 py-0.5 uppercase ${
              didShrink
                ? 'border-pass/40 bg-pass/10 text-pass'
                : 'border-border-strong bg-elevated text-ink-muted'
            }`}
          >
            {didShrink && counterexample?.reduction_succeeded
              ? `Reduced ${Math.round(((origLen - reducedLen) / Math.max(1, origLen)) * 100)}%`
              : counterexample?.budget_exhausted
              ? 'Budget Exhausted — Original Preserved'
              : 'Original Preserved'}
          </span>
          {typeof counterexample?.reduction_attempts === 'number' && (
            <span className="text-ink-subtle">{counterexample.reduction_attempts} attempts</span>
          )}
        </div>
      </div>

      <div className="mt-3 grid gap-3 md:grid-cols-11">
        <div className="rounded-md border border-border bg-canvas p-3 md:col-span-5">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
              Original Failing Input ({origLen} chars)
            </span>
            <button
              type="button"
              onClick={() => copyText('orig', orig)}
              className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-muted hover:text-ink"
            >
              {copied === 'orig' ? <Check className="h-3 w-3 text-pass" /> : <Copy className="h-3 w-3" />}
              {copied === 'orig' ? 'Copied' : 'Copy'}
            </button>
          </div>
          <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-ink-muted">
            {orig}
          </pre>
        </div>

        <div className="hidden items-center justify-center md:col-span-1 md:flex">
          <div className="flex h-7 w-7 items-center justify-center rounded-full border border-engine/40 bg-engine/10 text-engine">
            <ArrowRight className="h-3.5 w-3.5" />
          </div>
        </div>

        <div className="rounded-md border border-engine/40 bg-canvas p-3 md:col-span-5">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] uppercase tracking-wider text-engine">
              Minimized Failing Input ({reducedLen} chars)
            </span>
            <button
              type="button"
              onClick={() => copyText('min', reduced || orig)}
              className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-muted hover:text-ink"
            >
              {copied === 'min' ? <Check className="h-3 w-3 text-pass" /> : <Copy className="h-3 w-3" />}
              {copied === 'min' ? 'Copied' : 'Copy'}
            </button>
          </div>
          <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-fail">
            {reduced || orig}
          </pre>
        </div>
      </div>
    </div>
  );
}
