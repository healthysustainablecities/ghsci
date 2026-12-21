import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import type { components } from '#lib/api/schema.js';
import PrivacyNotice from './PrivacyNotice.svelte';

type Notice = components['schemas']['PrivacyNotice'];

const UNSTATED: Notice['operator'] = {
	controller_name: null,
	controller_contact: null,
	dpo_contact: null,
	hosting_provider: null,
	supervisory_authority: null,
	legal_basis: null,
	third_country_transfers: null,
	log_retention_days: null,
	access_log_addresses: null,
	backup_retention_days: null
};

// What `GET /api/v1/privacy` answers on a deployment with accounts, Google
// sign-in, no mail relay and the default retention.
const NOTICE: Notice = {
	operator: UNSTATED,
	accounts: true,
	access_requests: true,
	oauth_providers: ['google'],
	mail_delivery: 'manual',
	retention: {
		session_idle_ttl_s: 7 * 86400,
		session_absolute_ttl_s: 30 * 86400,
		admin_session_idle_ttl_s: 12 * 3600,
		admin_session_absolute_ttl_s: 7 * 86400,
		expired_session_sweep_s: 900,
		invite_ttl_s: 7 * 86400,
		invite_retention_days: 90,
		access_request_retention_days: 90,
		rate_limit_window_s: 3600
	},
	geocoder: 'nominatim.openstreetmap.org'
};

test('what the operator has not stated, the page says they have not', async () => {
	// Never a guessed controller, legal basis or retention: the people running
	// a copy of GHSCI are not the people who wrote it.
	const screen = await render(PrivacyNotice, { notice: NOTICE });

	for (const sentence of [
		'The operator of this deployment has not stated who the controller is.',
		'The operator of this deployment has not stated how to contact them.',
		'The operator of this deployment has not stated a data protection officer.',
		'The operator of this deployment has not stated the legal basis for this processing.',
		'The operator of this deployment has not stated who hosts the server.',
		"The operator of this deployment has not stated how long the server's logs are kept.",
		'The operator of this deployment has not stated how long backups are kept.'
	]) {
		await expect.element(screen.getByText(sentence)).toBeInTheDocument();
	}
	await expect.element(screen.getByText(/has not stated its supervisory authority/)).toBeVisible();
	await expect.element(screen.getByText(/whether it keeps your full IP address/)).toBeVisible();
});

test('what the operator has stated is shown as they wrote it', async () => {
	const screen = await render(PrivacyNotice, {
		notice: {
			...NOTICE,
			operator: {
				...UNSTATED,
				controller_name: 'Example University',
				controller_contact: 'privacy@example.org',
				legal_basis: 'Public task (GDPR Art. 6(1)(e))',
				log_retention_days: 14,
				access_log_addresses: 'network',
				backup_retention_days: 56
			}
		}
	});

	await expect.element(screen.getByText('Example University')).toBeVisible();
	await expect.element(screen.getByText('privacy@example.org')).toBeVisible();
	await expect.element(screen.getByText('Public task (GDPR Art. 6(1)(e))')).toBeVisible();
	await expect.element(screen.getByText(/security events included: 14 days/)).toBeVisible();
	await expect.element(screen.getByText(/Backups keep copies for up to 56 days/)).toBeVisible();
	await expect.element(screen.getByText(/not the address itself/)).toBeVisible();
	await expect.element(screen.getByText(/who the controller is/)).not.toBeInTheDocument();
});

test('what the application does is stated from the settings it enforces', async () => {
	const screen = await render(PrivacyNotice, { notice: NOTICE });

	await expect
		.element(
			screen.getByText(
				'A sign-in ends after 7 days unused, and at most 30 days after it began (12 hours and 7 days for administrators). Ended ones are deleted within 15 minutes.'
			)
		)
		.toBeVisible();
	await expect
		.element(screen.getByText(/until an administrator answers it, and 90 days/))
		.toBeVisible();
	await expect.element(screen.getByText(/If you sign in with Google:/)).toBeVisible();
	await expect.element(screen.getByText(/The application sends no email/)).toBeVisible();
	await expect.element(screen.getByText(/OpenFreeMap \(tiles\.openfreemap\.org\)/)).toBeVisible();
	await expect
		.element(
			screen.getByText(/street addresses you look up are sent .* to nominatim\.openstreetmap\.org/)
		)
		.toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'Preferences › Account' }))
		.toHaveAttribute('href', '/preferences/account');
});

test('a deployment without accounts says so, and states no account retention', async () => {
	const screen = await render(PrivacyNotice, {
		notice: {
			...NOTICE,
			accounts: false,
			access_requests: false,
			oauth_providers: [],
			mail_delivery: null,
			retention: null
		}
	});

	await expect.element(screen.getByText(/has no sign-in, so it keeps no accounts/)).toBeVisible();
	await expect.element(screen.getByText(/A sign-in ends after/)).not.toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: 'Preferences › Account' }))
		.not.toBeInTheDocument();
	// The parts that do not depend on accounts are still there.
	await expect.element(screen.getByText(/OpenFreeMap/)).toBeVisible();
});
