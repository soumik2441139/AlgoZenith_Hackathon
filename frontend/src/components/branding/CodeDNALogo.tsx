/**
 * Custom geometric CodeDNA SVG brand mark (double-helix fused with code brackets).
 */

interface CodeDNALogoProps {
  size?: number;
  showWordmark?: boolean;
  subtitle?: string;
}

export function CodeDNALogo({
  size = 32,
  showWordmark = true,
  subtitle = 'Adversarial Lab',
}: CodeDNALogoProps) {
  return (
    <div className="inline-flex items-center gap-2.5 select-none">
      <div
        className="flex shrink-0 items-center justify-center rounded-lg border border-engine/35 bg-gradient-to-br from-engine/15 via-surface to-ai/15 shadow-sm"
        style={{ width: size, height: size }}
      >
        <svg
          width={Math.round(size * 0.62)}
          height={Math.round(size * 0.62)}
          viewBox="0 0 24 24"
          fill="none"
          xmlns="http://www.w3.org/2000/svg"
          aria-hidden="true"
        >
          <path
            d="M7 4C7 8.5 17 9.5 17 14C17 16.5 15.2 18.5 13 20"
            stroke="#06B6D4"
            strokeWidth="2"
            strokeLinecap="round"
          />
          <path
            d="M17 4C17 8.5 7 9.5 7 14C7 16.5 8.8 18.5 11 20"
            stroke="#8B5CF6"
            strokeWidth="2"
            strokeLinecap="round"
          />
          <line x1="8.5" y1="7" x2="15.5" y2="7" stroke="#E7EDF6" strokeOpacity="0.65" strokeWidth="1.4" strokeLinecap="round" />
          <line x1="9" y1="12" x2="15" y2="12" stroke="#06B6D4" strokeOpacity="0.85" strokeWidth="1.4" strokeLinecap="round" />
          <line x1="8.5" y1="17" x2="15.5" y2="17" stroke="#8B5CF6" strokeOpacity="0.75" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </div>
      {showWordmark && (
        <div className="leading-tight">
          <div className="text-sm font-semibold tracking-tight text-ink">
            Code<span className="text-engine">DNA</span>
          </div>
          {subtitle && (
            <div className="font-mono text-[10px] uppercase tracking-wider text-ink-subtle">
              {subtitle}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
