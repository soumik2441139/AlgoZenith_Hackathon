import { expect, test } from '@playwright/test';

test.describe('strict product authentication (non-demo build)', () => {
  test('direct product URLs show only the dedicated auth page and fetch no product data', async ({ page }) => {
    let productRequests = 0;
    await page.route('**/api/v1/auth/me', route => route.fulfill({
      status: 401, contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'AUTH_REQUIRED' } }),
    }));
    await page.route(/\/api\/v1\/(problems|history|dashboard|services|jobs|mistakes|providers)/,
      async route => { productRequests += 1; await route.abort(); });

    for (const path of ['/workspace', '/validation', '/problem-setter', '/mistakes', '/history', '/settings']) {
      await page.goto(path);
      await expect(page).toHaveURL(new RegExp(`/login\\?next=%2F${path.slice(1)}`));
      await expect(page.getByRole('heading', { name: 'SIGN IN TO CODEDNA' })).toBeVisible();
      await expect(page.locator('.monaco-editor')).toHaveCount(0);
      await expect(page.getByRole('link', { name: 'Programmer Workspace' })).toHaveCount(0);
    }
    expect(productRequests).toBe(0);
  });

  test('login restores a recognized destination and logout removes protected layout', async ({ page }) => {
    let authenticated = false;
    await page.route('**/api/v1/auth/me', route => route.fulfill({
      status: authenticated ? 200 : 401,
      contentType: 'application/json',
      body: authenticated
        ? JSON.stringify({ authenticated: true, is_anonymous: false, user_id: 'u_test',
          email: 'strict@example.invalid', display_name: 'Strict Test' })
        : JSON.stringify({ detail: { code: 'AUTH_REQUIRED' } }),
    }));
    await page.route('**/api/v1/auth/login', async route => {
      authenticated = true;
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ authenticated: true, user_id: 'u_test', email: 'strict@example.invalid' }) });
    });
    await page.route('**/api/v1/auth/logout', async route => {
      authenticated = false;
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    });
    await page.route('**/api/v1/services/status', route => route.fulfill({ status: 200,
      contentType: 'application/json', body: JSON.stringify({ backend: { status: 'ok' },
        ai_service: { status: 'disabled' }, validation_engine: { status: 'paused' },
        database: { status: 'ok' }, email_delivery: {}, observability: {}, config: {} }) }));

    await page.goto('/history');
    await expect(page).toHaveURL(/\/login\?next=%2Fhistory/);
    await page.getByLabel('Email').fill('strict@example.invalid');
    await page.getByLabel(/Password/).fill('TestPassword123!');
    await page.getByRole('button', { name: 'Sign In' }).click();
    await expect(page.locator('.fullscreen-preloader')).toBeVisible();
    await expect(page.locator('nav[aria-label="Main navigation"]')).toHaveCount(0);
    await expect(page).toHaveURL(/\/history$/);
    await page.getByRole('button', { name: 'SKIP [ESC]' }).click();
    await expect(page.locator('.fullscreen-preloader')).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Programmer Workspace' })).toBeVisible();

    await page.locator('button[title="Sign out"]').click();
    await expect(page).toHaveURL(/\/login\?next=%2F/);
    await expect(page.locator('.monaco-editor')).toHaveCount(0);
    await page.goBack();
    await expect(page.getByRole('link', { name: 'Programmer Workspace' })).toHaveCount(0);
    await page.goto('/history');
    await expect(page.getByRole('heading', { name: 'SIGN IN TO CODEDNA' })).toBeVisible();
  });
});
