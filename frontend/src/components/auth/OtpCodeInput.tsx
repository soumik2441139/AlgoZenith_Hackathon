import { useId, useRef, useState } from 'react';

interface OtpCodeInputProps {
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  hasError?: boolean;
  label?: string;
}

/**
 * Accessible 6-digit OTP input rendered as six distinct brutalist monospace slots
 * backed by a single semantic <input autocomplete="one-time-code" inputMode="numeric">.
 * Preserves leading zeros, supports full-code paste, mobile numeric keypad, and keyboard nav.
 */
export function OtpCodeInput({
  value,
  onChange,
  disabled = false,
  hasError = false,
  label = '6-digit verification code',
}: OtpCodeInputProps) {
  const id = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [focused, setFocused] = useState(false);

  const sanitized = value.replace(/\D/g, '').slice(0, 6);

  const handleChange = (raw: string) => {
    const digits = raw.replace(/\D/g, '').slice(0, 6);
    onChange(digits);
  };

  const activeIndex = Math.min(sanitized.length, 5);

  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted">
        {label}
      </label>
      <div
        className="relative"
        onClick={() => {
          if (!disabled) inputRef.current?.focus();
        }}
      >
        <input
          ref={inputRef}
          id={id}
          name="otp"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          pattern="[0-9]*"
          maxLength={6}
          value={sanitized}
          disabled={disabled}
          aria-label={label}
          aria-invalid={hasError}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          onChange={(e) => handleChange(e.target.value)}
          onPaste={(e) => {
            e.preventDefault();
            const pasted = e.clipboardData.getData('text') || '';
            const exactMatch = pasted.match(/\b(\d{6})\b/);
            handleChange(exactMatch ? exactMatch[1] : pasted);
          }}
          className="absolute inset-0 h-full w-full cursor-text opacity-0"
        />

        <div className="grid grid-cols-6 gap-2" aria-hidden="true">
          {Array.from({ length: 6 }).map((_, idx) => {
            const ch = sanitized[idx] ?? '';
            const isActive = focused && idx === activeIndex && !disabled;
            return (
              <div
                key={idx}
                className={`flex h-12 items-center justify-center border-2 font-mono text-xl font-bold transition-colors ${
                  hasError
                    ? 'border-fail bg-fail/10 text-fail'
                    : isActive
                    ? 'border-signal-orange bg-signal-orange/10 text-ink ring-1 ring-signal-orange'
                    : ch
                    ? 'border-light-outline bg-canvas text-ink dark:border-dark-outline'
                    : 'border-border-strong bg-canvas/60 text-ink-muted'
                } ${disabled ? 'opacity-60' : ''}`}
              >
                {ch || (isActive ? <span className="h-5 w-0.5 animate-pulse bg-signal-orange" /> : '·')}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
