import { expect, test, type Page } from '@playwright/test';

const viewports = [
  { width: 1920, height: 1080 },
  { width: 1440, height: 900 },
  { width: 1366, height: 768 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
];

async function mockSession(page: Page) {
  let authenticated = false;
  let productRequests = 0;
  await page.route('**/api/v1/auth/me', route => route.fulfill({
    status: authenticated ? 200 : 401, contentType: 'application/json',
    body: authenticated
      ? JSON.stringify({ authenticated: true, is_anonymous: false, user_id: 'u_preloader',
        email: 'preloader@example.invalid', display_name: 'Preloader Test' })
      : JSON.stringify({ detail: { code: 'AUTH_REQUIRED' } }),
  }));
  await page.route('**/api/v1/auth/login', route => {
    authenticated = true;
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });
  await page.route('**/api/v1/services/status', route => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({
      backend: { status: 'ok' }, ai_service: { status: 'disabled' },
      validation_engine: { status: 'paused' }, database: { status: 'ok' },
    }),
  }));
  await page.route(/\/api\/v1\/(history|dashboard|problems|jobs|mistakes)/, route => {
    productRequests += 1;
    return route.abort();
  });
  return {
    expire: () => { authenticated = false; },
    productRequests: () => productRequests,
  };
}

async function signIn(page: Page, destination = '/history', pauseBeforeSubmit = false) {
  await page.goto(destination);
  await expect(page).toHaveURL(new RegExp(`/login\\?next=%2F${destination.slice(1)}`));
  await page.getByLabel('Email').fill('preloader@example.invalid');
  await page.getByLabel(/Password/).fill('TestPassword123!');
  if (pauseBeforeSubmit) await page.clock.pauseAt(new Date());
  await page.getByRole('button', { name: 'Sign In' }).click();
}

test.describe('strict product authentication post-login preloader', () => {
for (const viewport of viewports) {
  test(`isolated preloader at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const session = await mockSession(page);
    await signIn(page, '/history', true);
    const preloader = page.locator('.fullscreen-preloader');
    await expect(preloader).toBeVisible();
    await expect(page).toHaveURL(/\/history$/);
    await expect(page.locator('nav[aria-label="Main navigation"], aside, .monaco-editor')).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Validation History', exact: true })).toHaveCount(0);
    expect(session.productRequests()).toBe(0);

    for (const [progress, advance] of [[10, 135], [50, 540], [90, 540]] as const) {
      await page.clock.runFor(advance);
      const actual = Number((await preloader.locator('span.tabular-nums').innerText()).replace('%', ''));
      expect(actual).toBeGreaterThanOrEqual(progress - 10);
      expect(actual).toBeLessThanOrEqual(progress + 10);
      const coverage = await preloader.evaluate(element => {
        const rect = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return { x: rect.x, y: rect.y, width: rect.width, height: rect.height,
          background: style.backgroundColor, scrollX: document.documentElement.scrollWidth,
          scrollY: document.documentElement.scrollHeight };
      });
      expect(coverage.x).toBe(0);
      expect(coverage.y).toBe(0);
      expect(coverage.width).toBe(viewport.width);
      expect(coverage.height).toBe(viewport.height);
      expect(coverage.background).toBe('rgb(16, 16, 16)');
      expect(coverage.scrollX).toBeLessThanOrEqual(viewport.width);
      expect(coverage.scrollY).toBeLessThanOrEqual(viewport.height);
      await expect(page.locator('nav[aria-label="Main navigation"], aside, .monaco-editor')).toHaveCount(0);
      await page.screenshot({ path: `e2e-screenshots/preloader-${viewport.width}x${viewport.height}-${progress}.png` });
    }

    await page.clock.runFor(1300);
    await expect(preloader).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Validation History', exact: true })).toBeVisible();
    await page.clock.resume();
    await page.reload();
    await expect(preloader).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Validation History', exact: true })).toBeVisible();
  });
}

test('Escape skips animation but still revalidates the session', async ({ page }) => {
  const session = await mockSession(page);
  await signIn(page, '/workspace');
  await expect(page.locator('.fullscreen-preloader')).toBeVisible();
  session.expire();
  await page.keyboard.press('Escape');
  await expect(page.locator('.fullscreen-preloader')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'SIGN IN TO CODEDNA' })).toBeVisible();
  await expect(page.locator('nav[aria-label="Main navigation"]')).toHaveCount(0);
});

test('reduced motion finishes without a delayed product mount', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mockSession(page);
  await signIn(page, '/history');
  await expect(page.locator('.fullscreen-preloader')).toHaveCount(0);
  await expect(page.getByText('VALIDATION HISTORY // AUDIT LOG')).toBeVisible();
});
});
