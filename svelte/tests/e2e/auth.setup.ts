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
import { API, STORAGE_STATE } from './fixtures';

/** Does the target actually enforce auth? Asked, not assumed: a 401 from an
 *  unauthenticated read is the deployment telling us directly, and it is the
 *  same probe the app's own docs use. Anything else (200, or unreachable) is
 *  treated as not-enforced so local dev keeps working untouched. */
async function authIsEnforced(): Promise<boolean> {
	try {
		const res = await fetch(`${API}/api/v1/projects`, { signal: AbortSignal.timeout(10_000) });
		return res.status === 401 || res.status === 403;
	} catch {
		return false;
	}
}

setup('sign in (or pass through when auth is off)', async ({ page }) => {
	const email = process.env.GHSCI_E2E_EMAIL;
	if (!email) {
		// Passing through is correct ONLY when the target has auth disabled. On an
		// enforced-auth deployment it writes an empty session, every project read
		// 401s, and the suite reports "no analysed project" — a data problem — for
		// what is actually a missing credential. That silent degradation is why
		// this tier sat red for weeks after the multi-user cutover: the failure
		// never named itself. Refuse instead.
		if (await authIsEnforced()) {
			throw new Error(
				`${API} enforces authentication, but no credentials were provided. ` +
					`GHSCI_E2E_EMAIL is unset, so this run would sign in as nobody and every ` +
					`project read would 401. Provide GHSCI_E2E_EMAIL / GHSCI_E2E_PASSWORD / ` +
					`GHSCI_E2E_TOTP_SECRET for a dedicated e2e account, or point this tier at a ` +
					`target with auth disabled.`
			);
		}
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
	await page.getByLabel('Password', { exact: true }).fill(password);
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
