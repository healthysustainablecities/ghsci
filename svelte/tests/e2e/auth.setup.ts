// Remote deployments run enforced auth: every project read is 401 without a
// session. This setup project signs in ONCE through the real UI (password,
// then TOTP computed from the shared secret) and saves the browser state for
// every spec. Locally (auth disabled, no GHSCI_E2E_EMAIL) it writes an empty
// state and the suite behaves exactly as before.
//
// Credentials come from the environment — on the self-hosted runner these are
// repository secrets for a DEDICATED e2e account, never a person's:
//   GHSCI_E2E_EMAIL / GHSCI_E2E_PASSWORD / GHSCI_E2E_TOTP_SECRET
import { test as setup, expect } from '@playwright/test';
import * as OTPAuth from 'otpauth';
import { STORAGE_STATE } from './fixtures';

setup('sign in (or pass through when auth is off)', async ({ page }) => {
	const email = process.env.GHSCI_E2E_EMAIL;
	if (!email) {
		// Auth-disabled target (local dev): persist an empty state so the
		// storageState path exists for the main project either way.
		await page.context().storageState({ path: STORAGE_STATE });
		return;
	}
	const password = process.env.GHSCI_E2E_PASSWORD;
	const totpSecret = process.env.GHSCI_E2E_TOTP_SECRET;
	if (!password || !totpSecret) {
		throw new Error(
			'GHSCI_E2E_EMAIL is set but GHSCI_E2E_PASSWORD / GHSCI_E2E_TOTP_SECRET are not — ' +
				'all three secrets are required for an authenticated target.'
		);
	}

	await page.goto('/');
	await page.getByLabel(/email/i).fill(email);
	await page.getByLabel(/password/i).fill(password);
	await page.getByRole('button', { name: /sign in/i }).click();

	// TOTP challenge: compute the current code from the shared secret.
	const totp = new OTPAuth.TOTP({ secret: OTPAuth.Secret.fromBase32(totpSecret) });
	const codeField = page.getByLabel(/code/i);
	await expect(codeField).toBeVisible({ timeout: 15_000 });
	await codeField.fill(totp.generate());
	await page.getByRole('button', { name: /verify/i }).click();

	// Signed in when an authenticated-only surface answers.
	await expect
		.poll(async () => (await page.request.get('/api/v1/projects')).status(), {
			timeout: 15_000
		})
		.toBe(200);
	await page.context().storageState({ path: STORAGE_STATE });
});
