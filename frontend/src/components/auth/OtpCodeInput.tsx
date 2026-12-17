import { useEffect, useRef, useState } from 'react';

interface OtpCodeInputProps {
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  hasError?: boolean;
  verified?: boolean;
  autoFocus?: boolean;
  id?: string;
  label?: string;
}

/**
 * Accessible 6-digit brutalist OTP input (Stitch Credential Verification Mono).
 *
 * Uses a single semantic `<input type="text" inputMode="numeric" autoComplete="one-time-code">`
 * overlaid on 6 sharp monospace slots so:
 * - Leading zeros (`004291`) are preserved as strings
 * - Full-code paste & iOS/Android SMS/email autofill work natively
 * - Entering a digit triggers a crisp orange slot-pulse border animation
 * - Active slot displays a blinking signal-orange caret
 */
export function OtpCodeInput({
  value,
  onChange,
  disabled = false,
  hasError = false,
  verified = false,
  autoFocus = true,
  id = 'otp-code-input',
  label = '6-digit verification code',
}: OtpCodeInputProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const prevLenRef = useRef(0);
  const [focused, setFocused] = useState(false);
  const [pulseState, setPulseState] = useState<{ index: number; seq: number }>({ index: -1, seq: 0 });

  const sanitized = value.replace(/\D/g, '').slice(0, 6);
  const activeIndex = Math.min(sanitized.length, 5);

  useEffect(() => {
    if (autoFocus && !disabled) {
      inputRef.current?.focus();
    }
  }, [autoFocus, disabled]);

  const handleChange = (raw: string) => {
    const digits = raw.replace(/\D/g, '').slice(0, 6);
    if (digits.length > prevLenRef.current) {
      setPulseState((prev) => ({ index: digits.length - 1, seq: prev.seq + 1 }));
    }
    prevLenRef.current = digits.length;
    onChange(digits);
  };

  return (
    <div className="w-full flex flex-col items-center">
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <div
        className="relative inline-flex items-center justify-center gap-2 cursor-text"
        onClick={() => inputRef.current?.focus()}
      >
        <input
          ref={inputRef}
          id={id}
          type="text"
          inputMode="numeric"
          pattern="[0-9]*"
          autoComplete="one-time-code"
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

        <div className="flex items-center justify-center gap-1.5 sm:gap-2" aria-hidden="true">
          {Array.from({ length: 6 }).map((_, idx) => {
            const ch = sanitized[idx] ?? '';
            const isActive = !verified && !disabled && focused && idx === activeIndex;
            const slotStyle = verified
              ? 'border-pass bg-pass/10 text-pass'
              : hasError
                ? 'border-fail bg-fail/10 text-fail'
                : isActive
                  ? 'border-signal-orange bg-light-surface-container dark:bg-dark-surface-container text-ink'
                  : ch
                    ? 'border-light-outline dark:border-dark-outline bg-light-surface-container-low dark:bg-dark-background text-ink'
                    : 'border-light-outline-variant dark:border-dark-outline-variant bg-light-surface-container-low dark:bg-dark-background text-ink-muted';

            return (
              <div
                key={idx}
                className={`relative flex h-12 w-10 sm:h-14 sm:w-11 items-center justify-center border-2 font-mono text-lg sm:text-2xl font-bold tabular-nums select-none transition-colors duration-150 ${slotStyle} ${
                  disabled && !verified ? 'opacity-60' : ''
                }`}
              >
                {ch ? (
                  <span>{ch}</span>
                ) : isActive ? (
                  <span className="inline-block h-6 w-0.5 bg-signal-orange animate-caret" />
                ) : null}

                {pulseState.index === idx && !verified && (
                  <span
                    key={`${idx}-${pulseState.seq}`}
                    className="pointer-events-none absolute inset-0 border-2 border-signal-orange animate-slot-pulse"
                  />
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
