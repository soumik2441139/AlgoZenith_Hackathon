import { describe, expect, it } from 'vitest';
import { safeNextPath } from './safeNext';

describe('post-auth destination', () => {
  it('keeps recognized product destinations and their query', () => {
    expect(safeNextPath('/workspace')).toBe('/workspace');
    expect(safeNextPath('/history?session=ses_123')).toBe('/history?session=ses_123');
  });

  it.each([
    'https://evil.example/workspace', '//evil.example', '/\\evil.example',
    '/%2fevil.example', '/%5cevil.example', '/login', '/verify-email',
    'javascript:alert(1)', '/unknown', '',
  ])('rejects unsafe or non-product destination %s', (input) => {
    expect(safeNextPath(input)).toBe('/');
  });
});
