const PROTECTED_PATHS = new Set([
  '/', '/workspace', '/validation', '/problem-setter', '/mistakes', '/history', '/settings',
]);

/** Preserve only known, same-origin product destinations across authentication. */
export function safeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\') ||
      /%2f|%5c|[\u0000-\u001f]/i.test(raw)) return '/';
  try {
    const url = new URL(raw, 'https://app.codedna.in');
    if (url.origin !== 'https://app.codedna.in' || !PROTECTED_PATHS.has(url.pathname)) return '/';
    return `${url.pathname}${url.search}`;
  } catch {
    return '/';
  }
}
