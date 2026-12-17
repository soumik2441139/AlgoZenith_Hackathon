import { useState } from 'react';
import { Link } from 'react-router-dom';

/**
 * CodeDNA — Brutalist Adversarial Engineering Landing Page (pulled directly from Stitch screen 01).
 */
function StudioLink({
  to,
  className,
  children,
}: {
  to: string;
  className?: string;
  children: React.ReactNode;
}) {
  const host = typeof window !== 'undefined' ? window.location.hostname.toLowerCase() : '';
  const path = to.startsWith('/') ? to : `/${to}`;
  const sep = path.includes('?') ? '&' : '?';
  const gatedTarget = `${path}${sep}auth=signin`;
  if (host === 'codedna.in' || host === 'www.codedna.in') {
    return (
      <a href={`https://app.codedna.in${gatedTarget}`} className={className}>
        {children}
      </a>
    );
  }
  return (
    <Link to={gatedTarget} className={className}>
      {children}
    </Link>
  );
}

export function LandingPage() {
  const [isDark, setIsDark] = useState<boolean>(() =>
    typeof document !== 'undefined'
      ? document.documentElement.classList.contains('dark')
      : true
  );

  const toggleTheme = () => {
    const nextDark = !document.documentElement.classList.contains('dark');
    if (nextDark) document.documentElement.classList.add('dark');
    else document.documentElement.classList.remove('dark');
    try {
      localStorage.setItem('codedna-theme', nextDark ? 'dark' : 'light');
    } catch {
      // ignore
    }
    setIsDark(nextDark);
  };

  return (
    <div className="dot-grid-bg min-h-screen bg-light-background text-light-on-background dark:bg-dark-background dark:text-dark-on-background font-mono antialiased">
      {/* 1. NAVBAR */}
      <header className="sticky top-0 z-40 border-b-2 border-light-outline bg-light-background dark:border-dark-outline dark:bg-dark-background">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-4 px-6">
          <Link to="/landing" className="group flex shrink-0 items-center gap-2">
            <span className="inline-block h-4 w-4 border-2 border-light-outline bg-signal-orange transition-transform group-hover:rotate-90 dark:border-dark-outline" />
            <span className="font-mono text-base font-bold uppercase tracking-tight">
              CODEDNA<span className="text-signal-orange">.SYS</span>
            </span>
          </Link>

          <nav className="hidden items-center gap-6 md:flex">
            <StudioLink to="/" className="text-xs uppercase tracking-wider text-ink-muted hover:text-signal-orange">
              [01] ENGINE
            </StudioLink>
            <StudioLink to="/workspace" className="text-xs uppercase tracking-wider text-ink-muted hover:text-signal-orange">
              [02] WORKSPACE
            </StudioLink>
            <StudioLink to="/mistakes" className="text-xs uppercase tracking-wider text-ink-muted hover:text-signal-orange">
              [03] GRAPH
            </StudioLink>
            <StudioLink to="/problem-setter" className="text-xs uppercase tracking-wider text-ink-muted hover:text-signal-orange">
              [04] MUTATION
            </StudioLink>
          </nav>

          <div className="flex shrink-0 items-center gap-2 sm:gap-3">
            <button
              type="button"
              onClick={toggleTheme}
              className="flex h-9 sm:h-10 items-center gap-1.5 border-2 border-light-outline bg-light-surface px-2.5 sm:px-3 text-xs font-semibold uppercase hover:bg-light-surface-container dark:border-dark-outline dark:bg-dark-surface dark:hover:bg-dark-surface-container"
            >
              <span className="inline-block h-2 w-2 bg-signal-orange" />
              <span>{isDark ? 'DARK' : 'LIGHT'}</span>
            </button>
            <StudioLink
              to="/"
              className="split-cap-btn inline-flex h-9 sm:h-10 items-stretch border-2 border-light-outline text-xs font-semibold uppercase tracking-wider dark:border-dark-outline"
            >
              <span className="flex w-8 sm:w-9 items-center justify-center border-r-2 border-light-outline bg-signal-orange font-bold text-on-signal-orange dark:border-dark-outline">
                <span className="cap-arrow inline-block">→</span>
              </span>
              <span className="flex items-center bg-light-primary px-2.5 sm:px-3.5 py-1.5 sm:py-2 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                <span className="sm:hidden">Studio</span>
                <span className="hidden sm:inline">Launch Studio</span>
              </span>
            </StudioLink>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-8 px-4 py-8 sm:space-y-12 sm:px-6 sm:py-12">
        {/* 2. OPEN-CANVAS HERO SECTION */}
        <section className="space-y-6 sm:space-y-8 text-center">
          <div className="inline-flex items-center gap-2 border-2 border-light-outline bg-light-surface px-3 py-1 dark:border-dark-outline dark:bg-dark-surface">
            <span className="animate-blink inline-block h-2 w-2 bg-signal-orange" />
            <span className="text-[10px] sm:text-[11px] font-semibold uppercase tracking-widest">
              ADVERSARIAL CODE INTELLIGENCE // V2.4
            </span>
          </div>

          <h1 className="font-display text-3xl font-bold uppercase tracking-tight sm:text-5xl md:text-6xl">
            CHALLENGE. VERIFY.
          </h1>

          <p className="mx-auto max-w-2xl text-sm text-ink-muted">
            Don&apos;t let AI solve your problem. Let it challenge your solution. AI hypothesizes, an isolated C++17 execution engine verifies, and persistent Mistake Memory helps you stop repeating edge-case bugs.
          </p>

          {/* CENTERED WORKFLOW DIAGRAM */}
          <div className="mx-auto max-w-4xl border-2 border-light-outline bg-light-surface p-5 dark:border-dark-outline dark:bg-dark-surface">
            <svg viewBox="0 0 820 140" className="h-auto w-full" aria-label="CodeDNA Adversarial Validation Pipeline">
              <line x1="150" y1="70" x2="310" y2="70" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="2" strokeDasharray="6 6" />
              <line x1="150" y1="70" x2="310" y2="70" stroke="#EA580C" strokeWidth="2.5" className="animate-packet" />
              <line x1="510" y1="70" x2="670" y2="70" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="2" strokeDasharray="6 6" />
              <line x1="510" y1="70" x2="670" y2="70" stroke="#EA580C" strokeWidth="2.5" className="animate-packet" />

              <rect x="16" y="34" width="144" height="72" className="fill-light-surface-container-low stroke-light-outline dark:fill-dark-background dark:stroke-dark-outline" strokeWidth="2" />
              <rect x="26" y="44" width="8" height="8" fill="#EA580C" />
              <text x="42" y="52" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">01_AI_HYPOTHESIS</text>
              <text x="26" y="76" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">Edge-case stress</text>
              <text x="26" y="92" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">generator + AST</text>

              <rect x="310" y="20" width="200" height="100" className="fill-light-primary stroke-light-outline dark:fill-dark-surface-container dark:stroke-dark-outline" strokeWidth="2.5" />
              <rect x="322" y="32" width="10" height="10" fill="#EA580C" />
              <text x="340" y="42" className="fill-light-on-primary font-mono text-[12px] font-bold dark:fill-dark-on-surface">02_CPP17_SANDBOX</text>
              <text x="322" y="68" className="fill-light-on-primary font-mono text-[10px] opacity-80 dark:fill-dark-on-surface-variant">Isolated Reference vs.</text>
              <text x="322" y="84" className="fill-light-on-primary font-mono text-[10px] opacity-80 dark:fill-dark-on-surface-variant">Candidate Differential</text>
              <text x="322" y="102" fill="#EA580C" className="font-mono text-[10px] font-bold">STATUS: DETERMINISTIC</text>

              <rect x="660" y="34" width="144" height="72" className="fill-light-surface-container-low stroke-light-outline dark:fill-dark-background dark:stroke-dark-outline" strokeWidth="2" />
              <rect x="670" y="44" width="8" height="8" fill="#EA580C" />
              <text x="686" y="52" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">03_MISTAKE_DNA</text>
              <text x="670" y="76" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">Delta-shrunk proof</text>
              <text x="670" y="92" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">+ persistent graph</text>
            </svg>
          </div>

          <div className="flex flex-wrap items-center justify-center gap-4">
            <StudioLink
              to="/workspace"
              className="split-cap-btn inline-flex items-stretch border-2 border-light-outline text-xs font-bold uppercase tracking-wider dark:border-dark-outline"
            >
              <span className="flex w-10 items-center justify-center border-r-2 border-light-outline bg-signal-orange text-on-signal-orange dark:border-dark-outline">
                <span className="cap-arrow inline-block">→</span>
              </span>
              <span className="flex items-center bg-light-primary px-5 py-3 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                Challenge a Solution
              </span>
            </StudioLink>
            <StudioLink
              to="/"
              className="border-2 border-light-outline bg-light-surface px-5 py-3 text-xs font-bold uppercase tracking-wider hover:bg-light-surface-container dark:border-dark-outline dark:bg-dark-surface dark:hover:bg-dark-surface-container"
            >
              Open Command Center
            </StudioLink>
          </div>
        </section>

        {/* 3. CORE ARCHITECTURE BENTO */}
        <section className="space-y-4">
          <div className="flex items-center justify-between border-b-2 border-light-outline pb-2 dark:border-dark-outline">
            <span className="text-xs font-bold uppercase tracking-widest">
              // SECTION 001: ADVERSARIAL PIPELINE ARCHITECTURE
            </span>
            <span className="text-xs font-bold uppercase text-signal-orange">ZERO FABRICATION</span>
          </div>
          <div className="grid grid-cols-1 border-2 border-light-outline bg-light-surface dark:border-dark-outline dark:bg-dark-surface md:grid-cols-3">
            <div className="border-b-2 border-light-outline p-6 dark:border-dark-outline md:border-b-0 md:border-r-2">
              <div className="text-xs font-bold uppercase text-signal-orange">01 // PROGRAMMER WORKSPACE</div>
              <h2 className="mt-2 text-base font-bold uppercase">3-Pane Brutalist C++17 IDE</h2>
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                Monaco C++17 editor paired with formal constraints, adversarial test strategies, and honest AI hypothesis separation.
              </p>
            </div>
            <div className="border-b-2 border-light-outline p-6 dark:border-dark-outline md:border-b-0 md:border-r-2">
              <div className="text-xs font-bold uppercase text-signal-orange">02 // MUTATION LAB</div>
              <h2 className="mt-2 text-base font-bold uppercase">Problem Setter Audit Matrix</h2>
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                Stress-test weak suites against intentionally flawed mutants and verify kill rates without confusing inconclusive runs for passes.
              </p>
            </div>
            <div className="p-6">
              <div className="text-xs font-bold uppercase text-signal-orange">03 // MISTAKE GRAPH</div>
              <h2 className="mt-2 text-base font-bold uppercase">Evidence-Linked Knowledge</h2>
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                Deduplicated failure fingerprints and shrunk counterexamples feed future validation strategies automatically.
              </p>
            </div>
          </div>
        </section>
      </main>
    </div>
  );
}
