import { expect, test } from '@playwright/test';

test.describe('CodeDNA End-to-End Verification (Mock Mode)', () => {
  test('exercises all 6 pages, workflows, persistence, and checks for console/network errors', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const failedRequests: string[] = [];

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        consoleErrors.push(msg.text());
      }
    });
    page.on('response', (res) => {
      if (res.status() >= 400 && !res.url().includes('favicon')) {
        failedRequests.push(`${res.status()} ${res.url()}`);
      }
    });

    // 1. Overview Page
    await page.goto('/');
    await expect(
      page.getByText("Don't let AI solve your problem. Let it challenge your solution.")
    ).toBeVisible();
    await expect(page.getByText('Validation Sessions', { exact: true })).toBeVisible();
    await expect(page.getByText('MOCK').first()).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/01-overview.png', fullPage: true });

    // 2. Programmer Workspace Page
    await page.getByRole('link', { name: 'Programmer Workspace' }).click();
    await expect(page).toHaveURL(/\/workspace$/);
    await expect(page.locator('#problem-select')).toBeVisible();
    // Wait for Monaco editor container to mount
    await expect(page.locator('.monaco-editor').first()).toBeVisible({ timeout: 20_000 });

    // Run Challenge Solution
    await page.getByRole('button', { name: 'Challenge Solution' }).click();
    await expect(page.getByText('Verified failure found')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('Simulated Mock Data').first()).toBeVisible();
    await expect(page.getByText('Counterexample Reduction')).toBeVisible();
    await expect(page.getByText('Expected Output')).toBeVisible();
    await expect(page.getByText('Actual Output')).toBeVisible();

    // Progressive Hints disclosure
    await page.getByRole('button', { name: 'Reveal Hint 1' }).click();
    await expect(page.getByText(/1 \/ 3 revealed/)).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/02-programmer-workspace.png', fullPage: true });

    // 3. Problem Setter Page
    await page.getByRole('link', { name: 'Problem Setter' }).click();
    await expect(page).toHaveURL(/\/problem-setter$/);
    await expect(page.getByText(/Registered Mutants/)).toBeVisible();
    await page.getByRole('button', { name: /Evaluate Test Suite Against/ }).click();
    await expect(page.getByText('Test-to-Mutant Detection Matrix')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('KILLED').first()).toBeVisible();
    await expect(page.getByRole('link', { name: /json/i })).toBeVisible();
    await expect(page.getByRole('link', { name: /txt/i })).toBeVisible();
    await expect(page.getByRole('link', { name: /md/i })).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/03-problem-setter.png', fullPage: true });

    // 4. Mistake Memory Page
    await page.getByRole('link', { name: 'Mistake Memory' }).click();
    await expect(page).toHaveURL(/\/mistakes$/);
    await expect(page.getByText('Evidence-Linked Mistake Memory')).toBeVisible();
    await expect(page.getByText('Simulated Mock Data').first()).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/04-mistake-memory.png', fullPage: true });

    // 5. Validation History Page & Reload Persistence
    await page.getByRole('link', { name: 'Validation History' }).click();
    await expect(page).toHaveURL(/\/history$/);
    await expect(page.getByText('Validation History').first()).toBeVisible();
    await expect(page.getByText('programmer').first()).toBeVisible();
    await expect(page.getByText('problem setter').first()).toBeVisible();

    await page.reload();
    await expect(page.getByText('programmer').first()).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/05-history.png', fullPage: true });

    // 6. Settings & Service Status Page
    await page.getByRole('link', { name: 'Settings & Status' }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(page.getByText('Main Application Backend')).toBeVisible();
    await expect(page.getByText('AI Intelligence Service (Soumik)')).toBeVisible();
    await expect(page.getByText('Adversarial Validation Engine (Raunak)')).toBeVisible();
    await expect(page.getByText('Local SQLite Database')).toBeVisible();
    await expect(page.getByText('Honest Simulation Policy')).toBeVisible();
    await page.screenshot({ path: 'e2e-screenshots/06-settings.png', fullPage: true });

    expect(failedRequests, `Unexpected failed HTTP responses: ${failedRequests.join(', ')}`).toEqual([]);
    expect(consoleErrors, `Unexpected console errors: ${consoleErrors.join(' | ')}`).toEqual([]);
  });
});
