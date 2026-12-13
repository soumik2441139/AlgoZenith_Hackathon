import { expect, test } from '@playwright/test';

test.describe('CodeDNA Phase 1 Production Foundation E2E (Deterministic Mock Mode)', () => {
  test('keeps mutant IDs unique after remove/add and enforces the ten-mutant cap', async ({ page }) => {
    await page.goto('/problem-setter');
    await expect(page.getByRole('heading', { name: /Registered Mutants \([1-9]/ })).toBeVisible();

    const add = page.getByRole('button', { name: 'Add Mutant' });
    await add.click();
    await add.click();
    await page.getByRole('button', { name: 'Remove Custom Mutant #1', exact: true }).click();
    await add.click();
    await expect(page.getByRole('button', { name: 'Remove Custom Mutant #2', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Remove Custom Mutant #3', exact: true })).toBeVisible();

    while ((await page.getByRole('button', { name: /^Remove / }).count()) < 10) {
      await add.click();
    }
    await add.click();
    await expect(page.getByText('Maximum 10 mutants per evaluation (aligned with sandbox engine limit).')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Registered Mutants (10)', exact: true })).toBeVisible();

    const request = page.waitForRequest((req) =>
      req.method() === 'POST' && req.url().endsWith('/api/v1/test-suites/evaluate')
    );
    await page.getByRole('button', { name: 'Evaluate Test Suite Against 10 Mutants' }).click();
    const payload = (await request).postDataJSON() as { mutants: { mutant_id: string }[] };
    expect(payload.mutants).toHaveLength(10);
    expect(new Set(payload.mutants.map((mutant) => mutant.mutant_id)).size).toBe(10);
  });

  test('auth lifecycle, cross-account isolation, and anonymous visitor isolation', async ({
    browser,
  }) => {
    const aliceCtx = await browser.newContext();
    const bobCtx = await browser.newContext();
    const anonCtx = await browser.newContext();

    const alice = await aliceCtx.newPage();
    const bob = await bobCtx.newPage();
    const anon = await anonCtx.newPage();

    const ts = Date.now();
    const aliceEmail = `alice-${ts}@example.com`;
    const bobEmail = `bob-${ts}@example.com`;

    // 1. Register Alice
    await alice.goto('/');
    await alice.getByRole('button', { name: 'Sign In' }).click();
    await alice.getByRole('button', { name: /Need an account\? Register/ }).click();
    await alice.getByLabel('Display Name').fill('Alice Dev');
    await alice.getByLabel('Email').fill(aliceEmail);
    await alice.getByLabel(/Password/).fill('StrongPass!123');
    await alice.getByRole('button', { name: 'Create Account' }).click();
    await expect(alice.getByText(`Signed in as ${aliceEmail}`)).toBeVisible();

    // 2. Alice runs a validation session and revalidates a revision
    await alice.getByRole('link', { name: 'Programmer Workspace' }).click();
    await expect(alice.locator('.monaco-editor').first()).toBeVisible({ timeout: 20_000 });
    await alice.getByRole('button', { name: 'Challenge Solution' }).click();
    await expect(alice.getByText('Verified failure found')).toBeVisible({ timeout: 15_000 });

    const revalBtn = alice.getByRole('button', { name: /Revalidate Revision/i });
    await expect(revalBtn).toBeVisible();
    await revalBtn.click();
    await expect(alice.getByText('Verified failure found')).toBeVisible({ timeout: 15_000 });

    // Alice sees her session in History
    await alice.getByRole('link', { name: 'Validation History' }).click();
    await expect(alice.getByText('programmer').first()).toBeVisible();

    // 3. Register Bob in a separate context — Bob MUST NOT see Alice's history or mistakes
    await bob.goto('/');
    await bob.getByRole('button', { name: 'Sign In' }).click();
    await bob.getByRole('button', { name: /Need an account\? Register/ }).click();
    await bob.getByLabel('Display Name').fill('Bob Dev');
    await bob.getByLabel('Email').fill(bobEmail);
    await bob.getByLabel(/Password/).fill('StrongPass!123');
    await bob.getByRole('button', { name: 'Create Account' }).click();
    await expect(bob.getByText(`Signed in as ${bobEmail}`)).toBeVisible();

    await bob.getByRole('link', { name: 'Validation History' }).click();
    await expect(bob.getByText('No validation sessions found')).toBeVisible();

    // 4. Anonymous visitor context MUST NOT see Alice's sessions either
    await anon.goto('/history');
    await expect(anon.getByText('No validation sessions found')).toBeVisible();

    // 5. Alice signs out -> session invalidated and header returns to Sign In
    await alice.locator('button[title="Sign out"]').click();
    await expect(alice.getByRole('button', { name: 'Sign In' })).toBeVisible();
    await expect(alice.getByText(/Anonymous demo session/)).toBeVisible();

    // 6. Alice logs back in and still sees her own history
    await alice.getByRole('button', { name: 'Sign In' }).click();
    await alice.getByLabel('Email').fill(aliceEmail);
    await alice.getByLabel(/Password/).fill('StrongPass!123');
    await alice.getByRole('button', { name: 'Sign In' }).last().click();
    await expect(alice.getByText(`Signed in as ${aliceEmail}`)).toBeVisible();
    await alice.getByRole('link', { name: 'Validation History' }).click();
    await expect(alice.getByText('programmer').first()).toBeVisible();

    await aliceCtx.close();
    await bobCtx.close();
    await anonCtx.close();
  });

  test('guards problem switching mid-run and displays incomplete Problem Setter verdicts honestly', async ({
    page,
  }) => {
    // Delay validation response to deterministically verify mid-run selector lock
    await page.route('**/api/v1/validation/sessions', async (route) => {
      if (route.request().method() === 'POST') {
        await new Promise((r) => setTimeout(r, 800));
      }
      await route.continue();
    });

    await page.goto('/workspace');
    await expect(page.locator('#problem-select')).toBeVisible();
    await expect(page.locator('.monaco-editor').first()).toBeVisible({ timeout: 20_000 });

    await page.getByRole('button', { name: 'Challenge Solution' }).click();
    // Selector must be disabled while validation is in flight
    await expect(page.locator('#problem-select')).toBeDisabled();
    await expect(page.getByText('Verified failure found')).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('#problem-select')).toBeEnabled();

    // Verify Problem Setter renders incomplete/inconclusive evaluation honestly (N/A rate, not 0% or success)
    await page.route('**/api/v1/test-suites/evaluate', async (route) => {
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({
          status: 204,
          headers: {
            'Access-Control-Allow-Origin': 'http://127.0.0.1:5173',
            'Access-Control-Allow-Credentials': 'true',
            'Access-Control-Allow-Methods': 'POST, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type',
          },
        });
        return;
      }
      const reqBody = route.request().postDataJSON() as { problem_id?: string };
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        headers: {
          'Access-Control-Allow-Origin': 'http://127.0.0.1:5173',
          'Access-Control-Allow-Credentials': 'true',
        },
        body: JSON.stringify({
          schema_version: '1.0.0',
          session_id: 'ps_incomplete_e2e',
          mode: 'problem_setter',
          problem_id: reqBody?.problem_id || 'max-element-negative',
          verdict: 'inconclusive',
          workflow_status: 'partially_completed',
          is_simulated: false,
          data_source: 'real',
          started_at: new Date().toISOString(),
          completed_at: new Date().toISOString(),
          summary_metrics: { tests_executed: 0, tests_failed: 0 },
          mutation_report: {
            schema_version: '1.0.0',
            total_mutants: 2,
            executable_mutants: 2,
            compilation_invalid_mutants: 0,
            detected_mutants: 0,
            surviving_mutants: 0,
            inconclusive_mutants: 2,
            complete: false,
            mutation_detection_rate_available: false,
            mutation_detection_rate: null,
            tests_generated: 5,
            tests_executed: 0,
            mutants: [],
            matrix: [],
            diagnostics: 'Budget exhausted before conclusive mutant evaluation.',
            data_source: 'real',
            is_simulated: false,
          },
        }),
      });
    });

    await page.getByRole('link', { name: 'Problem Setter' }).click();
    await expect(page.getByText(/Registered Mutants/)).toBeVisible();
    await page.getByRole('button', { name: /Evaluate Test Suite Against/ }).click();
    await expect(page.getByText('N/A').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/Incomplete \/ Inconclusive Evaluation/i)).toBeVisible();
  });
});
