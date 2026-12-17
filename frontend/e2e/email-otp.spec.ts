import { expect, test } from '@playwright/test';

test.describe('CodeDNA Email OTP Verification & Password Recovery UI E2E', () => {
  test('signup -> /verify-email -> wrong OTP -> refresh recovery -> valid leading-zero OTP -> authenticated', async ({
    page,
  }) => {
    let authenticated = false;
    let verifyAttempts = 0;

    await page.route('**/api/v1/auth/me', async (route) => {
      if (authenticated) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            authenticated: true,
            is_anonymous: false,
            user_id: 'usr_e2e_1',
            email: 'otpdev@example.com',
            display_name: 'OTP Dev',
          }),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            authenticated: false,
            is_anonymous: true,
            user_id: null,
            email: null,
            display_name: 'Anonymous Demo Session',
          }),
        });
      }
    });

    await page.route('**/api/v1/auth/register', async (route) => {
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: false,
          is_anonymous: false,
          verification_required: true,
          verification_method: 'email_otp',
          email_verified: false,
          challenge_id: 'otp_e2e_challenge_1',
          email_masked: 'ot***@example.com',
          expires_in: 300,
          resend_available_in: 60,
          email_delivery_status: 'sent',
          email_dispatched: true,
          user_id: 'usr_e2e_1',
          email: 'otpdev@example.com',
          display_name: 'OTP Dev',
          message: 'Verification email requested. Enter the 6-digit code sent to your email.',
        }),
      });
    });

    await page.route('**/api/v1/auth/verify-otp', async (route) => {
      const payload = route.request().postDataJSON() as { challenge_id: string; otp: string };
      verifyAttempts += 1;
      if (payload.otp !== '004291') {
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              code: 'OTP_INVALID_CODE',
              message: 'Incorrect verification code. Please check your email and try again.',
              remaining_attempts: 5 - verifyAttempts,
            },
          }),
        });
        return;
      }
      authenticated = true;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          verified: true,
          authenticated: true,
          is_anonymous: false,
          user_id: 'usr_e2e_1',
          email: 'otpdev@example.com',
          display_name: 'OTP Dev',
          message: 'Email verified. Welcome to CodeDNA.',
        }),
      });
    });

    // 1. Open app and register via Sign In modal
    await page.goto('/');
    await page.getByRole('button', { name: 'Sign In' }).click();
    await page.getByRole('button', { name: /Need an account\? Register/ }).click();
    await page.getByLabel('Display Name').fill('OTP Dev');
    await page.getByLabel('Email').fill('otpdev@example.com');
    await page.getByLabel(/Password/).fill('StrongPass!123');
    await page.getByRole('button', { name: 'Create Account' }).click();

    // 2. Redirected to /verify-email with masked email & honest delivery copy
    await expect(page).toHaveURL(/\/verify-email/);
    await expect(page.getByText('ot***@example.com')).toBeVisible();
    await expect(page.getByText(/Verification email requested/i)).toBeVisible();

    // 3. Submit wrong OTP -> shows clear error with remaining attempts
    const otpInput = page.getByLabel('6-digit verification code');
    await otpInput.fill('999999');
    await page.getByRole('button', { name: 'Verify Email' }).click();
    await expect(page.getByText(/Incorrect verification code/i)).toBeVisible();

    // 4. Reload page -> challenge metadata survives in sessionStorage (OTP is never stored)
    await page.reload();
    await expect(page.getByText('ot***@example.com')).toBeVisible();
    await expect(page.getByLabel('6-digit verification code')).toHaveValue('');

    // 5. Enter valid leading-zero OTP (004291) -> authenticated & redirected to app
    await page.getByLabel('6-digit verification code').fill('004291');
    await page.getByRole('button', { name: 'Verify Email' }).click();
    await expect(page.getByText(/Email verified/i)).toBeVisible();
    await expect(page).toHaveURL(/\/$/ , { timeout: 10_000 });
  });

  test('forgot password modal completes 3-step OTP password recovery flow', async ({ page }) => {
    await page.route('**/api/v1/auth/forgot-password', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          accepted: true,
          challenge_id: 'otp_reset_e2e_1',
          expires_in: 300,
          resend_available_in: 60,
          message: 'If an account exists for that email, a 6-digit password reset code has been requested.',
        }),
      });
    });

    await page.route('**/api/v1/auth/verify-reset-otp', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          verified: true,
          reset_token: 'rst_e2e_single_use_token_1234567890',
          expires_in: 600,
        }),
      });
    });

    await page.route('**/api/v1/auth/reset-password', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'password_reset',
          message: 'Password updated. All previous sessions have been revoked.',
        }),
      });
    });

    await page.goto('/');
    await page.getByRole('button', { name: 'Sign In' }).click();
    await page.getByRole('button', { name: /Forgot password\?/i }).click();
    await page.getByLabel('Email').fill('resetdev@example.com');
    await page.getByRole('button', { name: /Send Reset Code/i }).click();

    await expect(page.getByLabel('6-digit password reset code')).toBeVisible();
    await page.getByLabel('6-digit password reset code').fill('012345');
    await page.getByRole('button', { name: /Verify Reset Code/i }).click();

    await expect(page.getByLabel(/New Password/i)).toBeVisible();
    await page.getByLabel(/New Password/i).fill('BrandNewPass!789');
    await page.getByRole('button', { name: /Update Password/i }).click();

    await expect(page.getByText(/Password updated/i)).toBeVisible();
  });
});
