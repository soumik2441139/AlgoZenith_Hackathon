import { useEffect, useState, type MouseEvent } from 'react';
import { Link } from 'react-router-dom';
import { MousePhysicsField } from '../components/effects/MousePhysicsField';

const PIPELINE_STAGES = [
  {
    id: '01. ANALYZE',
    tag: 'STAGE 01 // AST HYPOTHESIS',
    metric: '12ms',
    title: 'Parse C++17 AST & Hypothesize Edge Vectors',
    desc: 'Identifies signed multiplication sites, modulo negative traps, and boundary loops before generating targeted adversarial stress inputs.',
  },
  {
    id: '02. STRESS',
    tag: 'STAGE 02 // ISOLATED SANDBOX',
    metric: '2000ms CAP',
    title: 'Execute Candidate vs. Reference Oracle in Isolation',
    desc: 'Compiles with g++ -std=c++17 and runs batched adversarial inputs inside network-blocked sandboxes with strict CPU & memory ceilings.',
  },
  {
    id: '03. SHRINK',
    tag: 'STAGE 03 // DELTA MINIMIZER',
    metric: '-99.6% SIZE',
    title: 'Delta-Shrink Failing Stress Vectors to Minimal Cases',
    desc: 'Binary-reduces 4,096-byte stress failures down to razor-sharp 14-byte counterexamples while verifying reproduction on every pass.',
  },
  {
    id: '04. PERSIST',
    tag: 'STAGE 04 // MISTAKE MEMORY',
    metric: 'GRAPH LINKED',
    title: 'Cluster Recurring Blind Spots & Prioritize Future Runs',
    desc: 'Links each verified counterexample into your account-scoped Mistake Memory graph so future challenges test your historical weaknesses first.',
  },
];

const TERMINAL_STEPS = [
  '> codedna challenge --file solution.cpp --std=c++17',
  '> [AI_HYPOTHESIS] overflow on n=10^5, k=999999937',
  '> [VERIFIED_BY_ENGINE] WA on test #412 (0.018s)',
  '> delta_shrink: 4,096B -> 14B minimal counterexample',
  '> [MISTAKE_GRAPH] linked cluster: integer_overflow (recurrence #3)',
];

const PRELOADER_SESSION_KEY = 'codedna_landing_boot_seen';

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

/**
 * Stitch 01 — Dual-Stream Syntax Decode Site Preloader (once per session, skippable via ESC).
 */
function LandingDecodePreloader({ onDone }: { onDone: () => void }) {
  const [pct, setPct] = useState(0);
  const [exiting, setExiting] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onDone();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onDone]);

  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      onDone();
      return;
    }
    const start = performance.now();
    let rafId = 0;
    let exited = false;
    let timer: number | null = null;

    const tick = (now: number) => {
      const elapsed = (now - start) / 1000;
      const p = Math.max(0, Math.min(1, elapsed / 1.15));
      setPct(Math.round(p * 100));
      if (elapsed >= 1.3 && !exited) {
        exited = true;
        setExiting(true);
        timer = window.setTimeout(onDone, 820);
        return;
      }
      rafId = window.requestAnimationFrame(tick);
    };
    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [onDone]);

  return (
    <div
      className={`fixed inset-0 z-50 flex items-center justify-center overflow-hidden select-none ${
        exiting ? 'cdna-split-open' : ''
      }`}
    >
      <div className="dot-grid-bg pointer-events-none absolute inset-0 bg-dark-background/85">
        <div className="absolute -top-12 left-12 h-80 w-80 rounded-full bg-signal-orange/30 blur-3xl" />
        <div className="absolute -bottom-12 right-12 h-80 w-80 rounded-full bg-light-background/15 blur-3xl" />
      </div>
      <div className="cdna-glass-curtain-a absolute inset-x-0 top-0 h-1/2" />
      <div className="cdna-glass-curtain-b absolute inset-x-0 bottom-0 h-1/2" />

      <div className="absolute inset-x-0 top-0 z-30 flex items-center justify-between p-5">
        <span className="font-mono text-xs uppercase tracking-wider text-dark-on-surface-variant">
          CODEDNA.SYS // BOOT_SEQUENCE
        </span>
        <button
          type="button"
          onClick={onDone}
          className="cdna-glass-pill h-8 cursor-pointer px-3 font-mono text-xs uppercase text-dark-on-surface hover:border-signal-orange hover:text-signal-orange"
        >
          SKIP [ESC]
        </button>
      </div>

      <div className="cdna-decode-stage relative z-20 w-full max-w-[680px] px-6">
        <div className="mb-3 flex items-center justify-between font-mono text-xs">
          <span className="tracking-wider text-signal-orange">
            {pct < 45 ? 'AST_PARSE()' : pct < 85 ? 'SANDBOX_ARM()' : 'READY'}
          </span>
          <span className="tabular-nums font-bold text-dark-on-surface">
            {String(pct).padStart(3, '0')}%
          </span>
        </div>

        <div className="relative overflow-hidden border border-light-background/20 bg-dark-background/55 px-6 py-8 shadow-[0_24px_64px_rgba(0,0,0,0.75)] backdrop-blur-xl">
          <span className="absolute left-2 top-2 h-3 w-3 border-l-2 border-t-2 border-signal-orange" />
          <span className="absolute bottom-2 right-2 h-3 w-3 border-b-2 border-r-2 border-signal-orange" />

          <div className="flex items-baseline justify-center gap-2 font-display text-6xl uppercase leading-none tracking-tight sm:text-[84px]">
            <span className="text-dark-on-surface">CODE</span>
            <span className="text-signal-orange">DNA</span>
          </div>

          <div className="relative mt-6 h-1 w-full overflow-hidden bg-dark-surface-container-highest">
            <div
              className="absolute bottom-0 left-0 top-0 bg-signal-orange shadow-[0_0_12px_rgba(234,88,12,0.95)]"
              style={{ width: `${pct / 2}%` }}
            />
            <div
              className="absolute bottom-0 right-0 top-0 bg-light-background shadow-[0_0_10px_rgba(242,239,230,0.85)]"
              style={{ width: `${pct / 2}%` }}
            />
          </div>
        </div>

        <div className="mt-3 flex items-center justify-between font-mono text-xs">
          <span className="uppercase text-dark-on-surface-variant">C++17 SANDBOX</span>
          <span className="tracking-wider text-dark-on-surface/85">0x7FFE_INIT</span>
        </div>
      </div>
    </div>
  );
}

/**
 * Updated Google Stitch CodeDNA Landing Page (Screen 01).
 */
export function LandingPage() {
  const [isDark, setIsDark] = useState<boolean>(() =>
    typeof document !== 'undefined'
      ? document.documentElement.classList.contains('dark')
      : true,
  );
  const [showBoot, setShowBoot] = useState<boolean>(() => {
    try {
      const host = window.location.hostname.toLowerCase();
      // Skip boot splash on localhost E2E runs or repeat visits in the same session
      if (host === 'localhost' || host === '127.0.0.1') return false;
      if (window.sessionStorage.getItem(PRELOADER_SESSION_KEY)) return false;
      window.sessionStorage.setItem(PRELOADER_SESSION_KEY, '1');
      return true;
    } catch {
      return false;
    }
  });
  const [stageIdx, setStageIdx] = useState(0);
  const [dnaInput, setDnaInput] = useState('TOURIST_CPP');
  const [dnaHandle, setDnaHandle] = useState('TOURIST_CPP');
  const [cardTilt, setCardTilt] = useState({ rx: 0, ry: 0, mx: 50, my: 50, active: false });
  const [terminalStep, setTerminalStep] = useState(4);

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

  const handleCardMove = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const px = (e.clientX - rect.left) / rect.width;
    const py = (e.clientY - rect.top) / rect.height;
    setCardTilt({
      rx: (0.5 - py) * 14,
      ry: (px - 0.5) * 16,
      mx: px * 100,
      my: py * 100,
      active: true,
    });
  };

  const handleBentoMove = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty('--mx', `${(((e.clientX - rect.left) / rect.width) * 100).toFixed(1)}%`);
    e.currentTarget.style.setProperty('--my', `${(((e.clientY - rect.top) / rect.height) * 100).toFixed(1)}%`);
    e.currentTarget.style.setProperty('--cell-glow', '1');
  };

  const handleBentoLeave = (e: MouseEvent<HTMLDivElement>) => {
    e.currentTarget.style.setProperty('--cell-glow', '0');
  };

  const activeStage = PIPELINE_STAGES[stageIdx];

  return (
    <div className="dot-grid-bg relative min-h-screen overflow-x-hidden bg-light-background font-mono text-light-on-background antialiased dark:bg-dark-background dark:text-dark-on-background">
      <MousePhysicsField />
      {showBoot && <LandingDecodePreloader onDone={() => setShowBoot(false)} />}

      {/* 1. NAVBAR */}
      <header className="sticky top-0 z-40 border-b-2 border-light-outline bg-light-background/95 backdrop-blur-sm dark:border-dark-outline dark:bg-dark-background/95">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-3 px-4 sm:px-6">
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
              aria-label="Toggle Light and Dark Mode"
              className="flex h-9 items-center gap-1.5 border-2 border-light-outline bg-light-surface px-2.5 text-xs font-semibold uppercase hover:bg-light-surface-container sm:h-10 sm:px-3 dark:border-dark-outline dark:bg-dark-surface dark:hover:bg-dark-surface-container"
            >
              <span className="inline-block h-2 w-2 bg-signal-orange" />
              <span>{isDark ? 'DARK' : 'LIGHT'}</span>
            </button>
            <StudioLink
              to="/"
              className="hidden h-10 items-center border-2 border-light-outline bg-light-surface px-3 text-xs font-semibold uppercase tracking-wider hover:border-signal-orange sm:inline-flex dark:border-dark-outline dark:bg-dark-surface"
            >
              SIGN IN
            </StudioLink>
            <StudioLink
              to="/workspace"
              className="split-cap-btn inline-flex h-9 items-stretch border-2 border-light-outline text-xs font-semibold uppercase tracking-wider sm:h-10 dark:border-dark-outline"
            >
              <span className="flex w-8 items-center justify-center border-r-2 border-light-outline bg-signal-orange font-bold text-on-signal-orange sm:w-9 dark:border-dark-outline">
                <span className="cap-arrow inline-block">→</span>
              </span>
              <span className="flex items-center bg-light-primary px-2.5 py-1.5 text-light-on-primary sm:px-3.5 sm:py-2 dark:bg-dark-primary dark:text-dark-on-primary">
                <span className="sm:hidden">Studio</span>
                <span className="hidden sm:inline">Launch Studio</span>
              </span>
            </StudioLink>
          </div>
        </div>
      </header>

      <main className="relative z-10 mx-auto max-w-7xl space-y-12 px-4 py-8 sm:space-y-16 sm:px-6 sm:py-12">
        {/* 2. OPEN-CANVAS HERO SECTION */}
        <section className="space-y-6 text-center sm:space-y-8">
          <div className="inline-flex items-center gap-2 border-2 border-light-outline bg-light-surface px-3 py-1 dark:border-dark-outline dark:bg-dark-surface">
            <span className="animate-blink inline-block h-2 w-2 bg-signal-orange" />
            <span className="text-[10px] font-semibold uppercase tracking-widest sm:text-[11px]">
              ADVERSARIAL CODE INTELLIGENCE // V2.4
            </span>
          </div>

          <h1 className="font-display text-4xl font-bold uppercase tracking-tight sm:text-6xl">
            CHALLENGE. VERIFY.
          </h1>

          {/* CENTERED INTERACTIVE WORKFLOW DIAGRAM */}
          <div
            onMouseMove={handleBentoMove}
            onMouseLeave={handleBentoLeave}
            className="bento-physics-cell mx-auto max-w-4xl border-2 border-light-outline bg-light-surface p-3 sm:p-5 dark:border-dark-outline dark:bg-dark-surface"
          >
            <span className="bento-reticle left-1.5 top-1.5 border-l-2 border-t-2 border-signal-orange" />
            <span className="bento-reticle bottom-1.5 right-1.5 border-b-2 border-r-2 border-signal-orange" />
            <svg viewBox="0 0 820 140" className="h-auto w-full" aria-label="CodeDNA Adversarial Validation Pipeline">
              <line x1="150" y1="70" x2="310" y2="70" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="2" strokeDasharray="6 6" />
              <line x1="150" y1="70" x2="310" y2="70" stroke="#EA580C" strokeWidth="2.5" className="animate-packet" />
              <line x1="510" y1="70" x2="670" y2="70" className="stroke-light-outline dark:stroke-dark-outline" strokeWidth="2" strokeDasharray="6 6" />
              <line x1="510" y1="70" x2="670" y2="70" stroke="#EA580C" strokeWidth="2.5" className="animate-packet" />

              <g className="svg-node-group">
                <rect x="16" y="34" width="134" height="72" className="node-frame fill-light-surface-container-low stroke-light-outline dark:fill-dark-background dark:stroke-dark-outline" strokeWidth="2" />
                <rect x="26" y="44" width="8" height="8" fill="#EA580C" />
                <text x="42" y="52" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">01_AI_HYPOTHESIS</text>
                <text x="26" y="76" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">Edge-case stress</text>
                <text x="26" y="92" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">generator + AST</text>
              </g>

              <g className="svg-node-group">
                <rect x="310" y="20" width="200" height="100" className="node-frame fill-light-primary stroke-light-outline dark:fill-dark-surface-container dark:stroke-dark-outline" strokeWidth="2.5" />
                <rect x="322" y="32" width="10" height="10" fill="#EA580C" />
                <text x="340" y="41" className="fill-light-on-primary font-mono text-[12px] font-bold dark:fill-dark-on-surface">C++17 SANDBOX</text>
                <text x="322" y="66" className="fill-light-on-primary font-mono text-[10px] dark:fill-dark-on-surface-variant">-fsanitize=address,ub</text>
                <text x="322" y="84" className="fill-light-on-primary font-mono text-[10px] dark:fill-dark-on-surface-variant">Oracle Diff + Shrinking</text>
                <rect x="322" y="96" width="176" height="6" className="fill-light-surface-container-high dark:fill-dark-surface-container-high" />
                <rect x="322" y="96" width="128" height="6" fill="#EA580C" />
              </g>

              <g className="svg-node-group">
                <rect x="670" y="34" width="134" height="72" className="node-frame fill-light-surface-container-low stroke-light-outline dark:fill-dark-background dark:stroke-dark-outline" strokeWidth="2" />
                <rect x="680" y="44" width="8" height="8" fill="#EA580C" />
                <text x="696" y="52" className="fill-light-on-surface font-mono text-[11px] font-bold dark:fill-dark-on-surface">03_DNA_MEMORY</text>
                <text x="680" y="76" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">14B Counterexample</text>
                <text x="680" y="92" className="fill-light-on-surface-variant font-mono text-[10px] dark:fill-dark-on-surface-variant">Persistent Graph</text>
              </g>
            </svg>
          </div>

          <h2 className="font-display text-4xl font-bold uppercase tracking-tight sm:text-6xl">
            LEARN.
          </h2>

          <p className="mx-auto max-w-2xl text-sm leading-relaxed text-ink-muted">
            Don&apos;t let AI solve your problem. Let it challenge your solution. AI hypothesizes adversarial inputs; our isolated C++17 engine verifies every failure and shrinks counterexamples to minimal reproducible cases.
          </p>

          <div className="flex flex-wrap items-center justify-center gap-4 pt-2">
            <StudioLink
              to="/workspace"
              className="split-cap-btn inline-flex items-stretch border-2 border-light-outline text-xs font-bold uppercase tracking-wider dark:border-dark-outline"
            >
              <span className="flex w-11 items-center justify-center border-r-2 border-light-outline bg-signal-orange font-bold text-on-signal-orange dark:border-dark-outline">
                <span className="cap-arrow inline-block">→</span>
              </span>
              <span className="flex items-center bg-light-primary px-6 py-3 text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary">
                Challenge Solution
              </span>
            </StudioLink>
            <StudioLink
              to="/"
              className="border-2 border-light-outline bg-light-surface px-6 py-3 text-xs font-bold uppercase tracking-wider hover:bg-light-surface-container dark:border-dark-outline dark:bg-dark-surface dark:hover:bg-dark-surface-container"
            >
              Inspect Command Center
            </StudioLink>
          </div>
        </section>

        {/* 3. INTERACTIVE 3D DNA PASS + 4-STAGE PIPELINE */}
        <section className="space-y-4">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="inline-block h-2.5 w-2.5 bg-signal-orange" />
              <span className="text-xs uppercase tracking-widest text-ink-muted">
                // SECTION: INTERACTIVE_PIPELINE
              </span>
            </div>
            <div className="h-px flex-1 bg-border" />
            <span className="text-xs text-ink-muted">001</span>
          </div>

          <div className="grid grid-cols-1 border-2 border-light-outline bg-light-surface lg:grid-cols-12 dark:border-dark-outline dark:bg-dark-surface">
            {/* Interactive 3D DNA Pass */}
            <div className="flex flex-col justify-between space-y-5 border-b-2 border-light-outline bg-light-surface-container-low p-6 lg:col-span-5 lg:border-b-0 lg:border-r-2 dark:border-dark-outline dark:bg-dark-background">
              <div className="dna-card-stage">
                <div
                  onMouseMove={handleCardMove}
                  onMouseLeave={() => setCardTilt({ rx: 0, ry: 0, mx: 50, my: 50, active: false })}
                  className="dna-card-3d cursor-pointer space-y-4 border-2 border-light-outline bg-light-primary p-5 text-light-on-primary dark:border-dark-outline dark:bg-dark-surface-container dark:text-dark-on-surface"
                  style={{
                    transform: cardTilt.active
                      ? `rotateX(${cardTilt.rx.toFixed(1)}deg) rotateY(${cardTilt.ry.toFixed(1)}deg)`
                      : 'rotateX(0deg) rotateY(0deg)',
                    ['--mx' as string]: `${cardTilt.mx.toFixed(1)}%`,
                    ['--my' as string]: `${cardTilt.my.toFixed(1)}%`,
                    ['--sheen-opacity' as string]: cardTilt.active ? 1 : 0,
                  }}
                >
                  <div className="flex items-center justify-between border-b border-light-outline-variant pb-2 text-xs dark:border-dark-outline-variant">
                    <span className="font-bold uppercase text-signal-orange">CODEDNA // DEV PASS</span>
                    <span className="uppercase">C++17</span>
                  </div>
                  <div className="space-y-1">
                    <div className="truncate font-mono text-xl font-bold uppercase tracking-tight">
                      {dnaHandle}
                    </div>
                    <div className="text-xs text-signal-orange">
                      KILL RATE: 94.2% // 19 CLUSTERS
                    </div>
                  </div>
                  <div className="flex items-center justify-between border-t border-light-outline-variant pt-2 text-[11px] uppercase dark:border-dark-outline-variant">
                    <span>SPRING 3D // HOVER</span>
                    <span className="inline-block h-3 w-3 bg-signal-orange" />
                  </div>
                </div>
              </div>

              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-[11px]">
                  <label htmlFor="dna-handle-input" className="font-semibold uppercase">
                    PERSONALIZE DNA CARD
                  </label>
                  <span className="tabular-nums text-ink-muted">{dnaInput.length}/20</span>
                </div>
                <div className="flex gap-2">
                  <input
                    id="dna-handle-input"
                    type="text"
                    maxLength={20}
                    value={dnaInput}
                    onChange={(e) => setDnaInput(e.target.value)}
                    className="min-w-0 flex-1 border-2 border-light-outline bg-light-surface px-3 py-1.5 font-mono text-xs uppercase text-ink dark:border-dark-outline dark:bg-dark-surface"
                  />
                  <button
                    type="button"
                    onClick={() => setDnaHandle(dnaInput.trim().toUpperCase() || 'TOURIST_CPP')}
                    className="border-2 border-light-outline bg-signal-orange px-3 py-1.5 text-xs font-bold uppercase text-on-signal-orange dark:border-dark-outline"
                  >
                    APPLY
                  </button>
                </div>
              </div>
            </div>

            {/* Interactive 4-Stage Pipeline Selector */}
            <div className="flex flex-col justify-between space-y-5 p-6 lg:col-span-7">
              <div className="grid grid-cols-2 border-2 border-light-outline sm:grid-cols-4 dark:border-dark-outline">
                {PIPELINE_STAGES.map((st, idx) => {
                  const active = idx === stageIdx;
                  return (
                    <button
                      key={st.id}
                      type="button"
                      onClick={() => setStageIdx(idx)}
                      className={`px-3 py-2.5 text-xs font-semibold uppercase transition-colors ${
                        idx < 2 ? 'border-b-2 sm:border-b-0' : ''
                      } ${idx % 2 === 0 ? 'border-r-2' : ''} ${
                        idx < 3 ? 'sm:border-r-2' : ''
                      } border-light-outline dark:border-dark-outline ${
                        active
                          ? 'bg-light-primary text-light-on-primary dark:bg-dark-primary dark:text-dark-on-primary'
                          : 'bg-light-surface text-ink-muted hover:text-ink dark:bg-dark-surface'
                      }`}
                    >
                      {st.id}
                    </button>
                  );
                })}
              </div>

              <div className="space-y-2 border-2 border-light-outline bg-light-surface-container-low p-5 dark:border-dark-outline dark:bg-dark-background">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-bold uppercase text-signal-orange">{activeStage.tag}</span>
                  <span className="font-semibold uppercase">{activeStage.metric}</span>
                </div>
                <h3 className="text-base font-bold uppercase">{activeStage.title}</h3>
                <p className="text-xs leading-relaxed text-ink-muted">{activeStage.desc}</p>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="uppercase text-ink-muted">
                  CLICK ANY STAGE TO INSPECT ENGINE FLOW
                </span>
                <StudioLink to="/validation" className="font-bold uppercase text-signal-orange hover:underline">
                  OPEN LIVE RUN →
                </StudioLink>
              </div>
            </div>
          </div>
        </section>

        {/* 4. TELEMETRY MATRIX (2x2 BENTO) */}
        <section className="space-y-4">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="inline-block h-2.5 w-2.5 bg-signal-orange" />
              <span className="text-xs uppercase tracking-widest text-ink-muted">
                // SECTION: TELEMETRY_MATRIX
              </span>
            </div>
            <div className="h-px flex-1 bg-border" />
            <span className="text-xs text-ink-muted">002</span>
          </div>

          <div className="grid grid-cols-1 border-2 border-light-outline bg-light-surface md:grid-cols-2 dark:border-dark-outline dark:bg-dark-surface">
            {/* Cell 1: Interactive terminal.sys */}
            <div
              onMouseMove={handleBentoMove}
              onMouseLeave={handleBentoLeave}
              className="bento-physics-cell flex min-h-[240px] flex-col justify-between border-b-2 border-light-outline bg-light-primary p-6 text-light-on-primary md:border-r-2 dark:border-dark-outline dark:bg-dark-surface-container dark:text-dark-on-surface"
            >
              <span className="bento-reticle left-2 top-2 border-l-2 border-t-2 border-signal-orange" />
              <span className="bento-reticle bottom-2 right-2 border-b-2 border-r-2 border-signal-orange" />
              <div className="flex items-center justify-between border-b border-light-outline-variant pb-3 dark:border-dark-outline-variant">
                <span className="text-xs uppercase tracking-widest">terminal.sys</span>
                <button
                  type="button"
                  onClick={() => setTerminalStep((s) => (s >= TERMINAL_STEPS.length ? 1 : s + 1))}
                  className="border border-signal-orange px-2.5 py-1 text-[11px] font-semibold uppercase text-signal-orange hover:bg-signal-orange hover:text-on-signal-orange"
                >
                  RUN STEP
                </button>
              </div>
              <div className="space-y-2 py-4 text-xs">
                {TERMINAL_STEPS.slice(0, terminalStep).map((line, i) => (
                  <div key={i}>
                    {line}
                    {i === terminalStep - 1 && (
                      <span className="animate-blink ml-1 inline-block h-3.5 w-2 bg-signal-orange align-middle" />
                    )}
                  </div>
                ))}
              </div>
              <div className="flex items-center justify-between border-t border-light-outline-variant pt-3 text-xs dark:border-dark-outline-variant">
                <span className="uppercase">ISOLATED DAYTONA / DOCKER</span>
                <span className="font-bold text-signal-orange">EXIT 1</span>
              </div>
            </div>

            {/* Cell 2: Dual-Mode Verification */}
            <div
              onMouseMove={handleBentoMove}
              onMouseLeave={handleBentoLeave}
              className="bento-physics-cell flex min-h-[240px] flex-col justify-between border-b-2 border-light-outline p-6 dark:border-dark-outline"
            >
              <span className="bento-reticle left-2 top-2 border-l-2 border-t-2 border-signal-orange" />
              <span className="bento-reticle bottom-2 right-2 border-b-2 border-r-2 border-signal-orange" />
              <div className="flex items-center justify-between border-b border-border pb-3 text-xs">
                <span className="font-bold uppercase text-signal-orange">DUAL-MODE ENGINE</span>
                <span className="text-ink-muted">PROGRAMMER + SETTER</span>
              </div>
              <div className="space-y-2 py-4">
                <h3 className="text-base font-bold uppercase">
                  Challenge Solutions &amp; Audit Mutation Suites
                </h3>
                <p className="text-xs leading-relaxed text-ink-muted">
                  Switch seamlessly between breaking a single C++17 candidate with minimized counterexamples and scoring a problem&apos;s test suite against intentional mutants.
                </p>
              </div>
              <div className="flex items-center justify-between border-t border-border pt-3 text-xs">
                <StudioLink to="/problem-setter" className="font-bold uppercase text-signal-orange hover:underline">
                  OPEN MUTATION LAB →
                </StudioLink>
                <span className="text-pass">100% VERIFIED</span>
              </div>
            </div>
          </div>
        </section>
      </main>
    </div>
  );
}
