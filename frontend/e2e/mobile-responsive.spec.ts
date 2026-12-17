import { expect, test } from '@playwright/test';

test.describe('CodeDNA Stitch Mobile Phone Screens (390x844)', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('renders mobile topbar, slide-down drawer, and all screens without horizontal overflow', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));

    // 1. Overview mobile shell + slide-down console drawer
    await page.goto('/');
    await expect(page.getByRole('button', { name: 'Open navigation menu' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Open command palette' })).toBeVisible();

    await page.getByRole('button', { name: 'Open navigation menu' }).click();
    const mobileNav = page.getByRole('navigation', { name: 'Mobile navigation' });
    await expect(mobileNav).toBeVisible();
    await expect(mobileNav.getByText(/01\. OVERVIEW \/\/ ACTIVE/)).toBeVisible();
    await mobileNav.getByText(/02\. WORKSPACE/).click();
    await expect(page).toHaveURL(/\/workspace/);

    // 2. Verify every primary mobile screen fits cleanly within 390px viewport
    for (const route of ['/landing', '/', '/workspace', '/problem-setter', '/mistakes', '/history', '/settings', '/verify-email']) {
      await page.goto(route);
      await page.waitForTimeout(250);
      const overflow = await page.evaluate(() => {
        return document.documentElement.scrollWidth - document.documentElement.clientWidth;
      });
      expect(overflow, `Horizontal overflow on ${route} at 390px`).toBeLessThanOrEqual(2);
    }

    expect(errors).toEqual([]);
  });
});
