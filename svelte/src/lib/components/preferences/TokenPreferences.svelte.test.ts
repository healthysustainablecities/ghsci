import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api }));
// An administrator's creation goes through the recent-MFA prompt; the prompt
// itself has its own tests, so here it only has to be the path taken.
const withRecentMfa = vi.hoisted(() => vi.fn(async (call: () => Promise<unknown>) => await call()));
vi.mock('#lib/admin/recentMfa.svelte.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/admin/recentMfa.svelte.js')>()),
	withRecentMfa
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import TokenPreferences from './TokenPreferences.svelte';
import { authStore } from '#lib/stores/auth.svelte.js';

const MEMBER = {
	id: 'u1',
	email: 'a@example.org',
	display_name: null,
	role: 'member',
	mfa_required: false,
	ui_language: null
};

const TOKEN = {
	id: 't1',
	name: 'Nightly notebook',
	prefix: 'ghsci_pat_AbCdEf123456',
	scopes: ['projects:read'],
	created_at: '2026-10-01T09:00:00Z',
	expires_at: '2026-12-30T09:00:00Z',
	last_used_at: null,
	expired: false
};

const RAW = 'ghsci_pat_ZyXwVu987654_' + 'a'.repeat(43);

function listing(overrides: Record<string, unknown> = {}) {
	return {
		data: {
			items: [TOKEN],
			scopes: ['projects:read', 'workflows:run'],
			default_expires_in_days: 90,
			max_expires_in_days: 365,
			reauthentication: 'password',
			...overrides
		},
		error: undefined,
		response: { status: 200 }
	};
}

beforeEach(() => {
	api.GET.mockReset().mockResolvedValue(listing());
	api.POST.mockReset();
	api.DELETE.mockReset();
	withRecentMfa.mockClear();
	authStore.setUser(MEMBER);
});

afterEach(() => authStore.clear());

const mount = () => render(Harness, { editor: TokenPreferences, client: new QueryClient() });

test('lists each token by name, scopes and dates, never the token itself', async () => {
	const screen = await mount();
	await expect.element(screen.getByText('Nightly notebook')).toBeVisible();
	await expect.element(screen.getByText('ghsci_pat_AbCdEf123456…')).toBeVisible();
	await expect.element(screen.getByText('Read projects', { exact: true }).first()).toBeVisible();
	await expect.element(screen.getByText('Never used')).toBeVisible();
	await expect.element(screen.getByText(/^Expires /)).toBeVisible();
	expect(api.GET).toHaveBeenCalledWith('/api/v1/auth/tokens');
});

test('a member confirms with their password and sees the new token once', async () => {
	api.POST.mockResolvedValue({
		data: { ...TOKEN, id: 't2', name: 'CI', token: RAW },
		error: undefined,
		response: { status: 201 }
	});
	const writeText = vi.fn().mockResolvedValue(undefined);
	Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });

	const screen = await mount();
	await screen.getByLabelText('Name').fill('CI');
	await screen.getByRole('checkbox', { name: /Run analyses/ }).click();
	await screen.getByRole('combobox', { name: 'Expires after' }).selectOptions('30');
	await screen.getByLabelText('Your password').fill('a-long-enough-passphrase-42');
	await screen.getByRole('button', { name: 'Create token' }).click();

	await expect.element(screen.getByText(RAW)).toBeVisible();
	expect(api.POST).toHaveBeenCalledWith('/api/v1/auth/tokens', {
		body: {
			name: 'CI',
			scopes: ['projects:read', 'workflows:run'],
			expires_in_days: 30,
			current_password: 'a-long-enough-passphrase-42'
		}
	});
	expect(withRecentMfa).not.toHaveBeenCalled();
	await expect.element(screen.getByLabelText('Your password')).toHaveValue('');

	await screen.getByRole('button', { name: 'Copy' }).click();
	expect(writeText).toHaveBeenCalledWith(RAW);

	await screen.getByRole('button', { name: 'Done' }).click();
	await expect.element(screen.getByText(RAW)).not.toBeInTheDocument();
});

test('a list that cannot be read again keeps the new token on screen', async () => {
	api.POST.mockResolvedValue({
		data: { ...TOKEN, id: 't2', name: 'CI', token: RAW },
		error: undefined,
		response: { status: 201 }
	});
	api.GET.mockResolvedValueOnce(listing()).mockResolvedValue({ error: { status: 503 } });
	const screen = await mount();
	await screen.getByLabelText('Name').fill('CI');
	await screen.getByLabelText('Your password').fill('a-long-enough-passphrase-42');
	await screen.getByRole('button', { name: 'Create token' }).click();
	await expect.element(screen.getByText(/could not be loaded/)).toBeVisible();
	await expect.element(screen.getByText(RAW)).toBeVisible();
});

test('a wrong password says so and shows no token', async () => {
	api.POST.mockResolvedValue({
		data: undefined,
		error: { code: 'invalid_credentials' },
		response: { status: 401 }
	});
	const screen = await mount();
	await screen.getByLabelText('Name').fill('CI');
	await screen.getByLabelText('Your password').fill('wrong');
	await screen.getByRole('button', { name: 'Create token' }).click();
	await expect.element(screen.getByText('That password is not right.')).toBeVisible();
	await expect.element(screen.getByText('Copy your new token now')).not.toBeInTheDocument();
});

test('an administrator is asked for an authenticator code, not a password', async () => {
	authStore.setUser({ ...MEMBER, role: 'admin' });
	api.GET.mockResolvedValue(listing({ reauthentication: 'authenticator' }));
	api.POST.mockResolvedValue({
		data: { ...TOKEN, token: RAW },
		error: undefined,
		response: { status: 201 }
	});
	const screen = await mount();
	await expect.element(screen.getByText(/asks for an authenticator code/)).toBeVisible();
	await expect.element(screen.getByLabelText('Your password')).not.toBeInTheDocument();
	await screen.getByLabelText('Name').fill('CI');
	await screen.getByRole('button', { name: 'Create token' }).click();
	await expect.element(screen.getByText(RAW)).toBeVisible();
	expect(withRecentMfa).toHaveBeenCalledOnce();
	expect(api.POST.mock.calls[0][1].body).not.toHaveProperty('current_password');
});

test('an account with no password is told why it cannot create one', async () => {
	api.GET.mockResolvedValue(listing({ reauthentication: 'unavailable', items: [] }));
	const screen = await mount();
	await expect.element(screen.getByText(/signs in with Google or GitHub only/)).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Create token' })).toBeDisabled();
	await expect.element(screen.getByText('No tokens yet.')).toBeVisible();
});

test('revoking asks first, then removes the token from the list', async () => {
	api.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: { status: 204 } });
	const screen = await mount();
	await screen.getByRole('button', { name: 'Revoke' }).click();
	api.GET.mockResolvedValue(listing({ items: [] }));
	await screen.getByRole('alertdialog').getByRole('button', { name: 'Revoke' }).click();
	expect(api.DELETE).toHaveBeenCalledWith('/api/v1/auth/tokens/{token_id}', {
		params: { path: { token_id: 't1' } }
	});
	await expect.element(screen.getByText('No tokens yet.')).toBeVisible();
});

test('signed out there is nothing to manage and nothing is fetched', async () => {
	authStore.clear();
	const screen = await mount();
	await expect.element(screen.getByText(/need an account/)).toBeVisible();
	expect(api.GET).not.toHaveBeenCalled();
});
