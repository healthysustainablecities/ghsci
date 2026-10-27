import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	get: vi.fn(),
	del: vi.fn(),
	post: vi.fn(),
	goto: vi.fn(),
	clearInvites: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	api: { GET: mocks.get, DELETE: mocks.del, POST: mocks.post }
}));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('#lib/admin/issuedInvites.svelte.js', () => ({
	issuedInvites: { clear: mocks.clearInvites }
}));

import AccountPreferences from './AccountPreferences.svelte';
import { authStore } from '#lib/stores/auth.svelte.js';

const USER = {
	id: 'u1',
	email: 'ada@example.org',
	display_name: null,
	role: 'member',
	mfa_required: false,
	ui_language: null
};

const PREVIEW = {
	projects: 2,
	reauthentication: 'password',
	reauthenticated: false,
	last_admin: false,
	backup_retention_days: 14
};

const STARTED = {
	operation_id: 'op-1',
	status: 'frozen',
	error_category: null,
	detail: null,
	projects_total: 2,
	projects_deleted: 0,
	cancellable: false
};

function answer(path: string, preview: Record<string, unknown> = PREVIEW) {
	if (path === '/api/v1/auth/me/deletion') return { data: preview, error: undefined };
	return { data: undefined, error: { code: 'not_found' }, response: { status: 404 } };
}

beforeEach(() => {
	mocks.get.mockReset().mockImplementation(async (path: string) => answer(path));
	mocks.del.mockReset();
	mocks.post.mockReset().mockResolvedValue({ error: undefined, response: { status: 204 } });
	mocks.goto.mockReset();
	mocks.clearInvites.mockReset();
	authStore.setUser(USER);
});

afterEach(() => authStore.clear());

async function openDialog(screen: Awaited<ReturnType<typeof render>>) {
	await screen.getByRole('button', { name: 'Delete my account…' }).click();
	await expect.element(screen.getByRole('alertdialog')).toBeVisible();
}

test('the confirmation says what goes, what stays, and that backups keep copies', async () => {
	const screen = await render(AccountPreferences);
	await openDialog(screen);

	const dialog = screen.getByRole('alertdialog');
	await expect.element(dialog.getByText(/signed out everywhere/)).toBeVisible();
	await expect
		.element(dialog.getByText(/Your 2 projects are deleted, with their results/))
		.toBeVisible();
	await expect.element(dialog.getByText(/within 14 days/)).toBeVisible();
	await expect.element(dialog.getByText(/cannot be undone/)).toBeVisible();
	// Nothing happens until the address and the password are both typed.
	const confirm = dialog.getByRole('button', { name: 'Delete my account' });
	await expect.element(confirm).toBeDisabled();
	await dialog.getByLabelText(/Type your email address/).fill('ada@example.org');
	await expect.element(confirm).toBeDisabled();
	await dialog.getByLabelText('Your password').fill('a-long-enough-passphrase-42');
	await expect.element(confirm).toBeEnabled();
});

test('closing the account sends the typed address and the password, then shows the deletion', async () => {
	mocks.del.mockResolvedValue({ data: STARTED, error: undefined });
	const screen = await render(AccountPreferences);
	await openDialog(screen);
	const dialog = screen.getByRole('alertdialog');
	await dialog.getByLabelText(/Type your email address/).fill('ada@example.org');
	await dialog.getByLabelText('Your password').fill('a-long-enough-passphrase-42');
	await dialog.getByRole('button', { name: 'Delete my account' }).click();

	expect(mocks.del).toHaveBeenCalledWith('/api/v1/auth/me', {
		body: { confirm_email: 'ada@example.org', current_password: 'a-long-enough-passphrase-42' }
	});
	await expect.element(screen.getByText('Your account is being deleted')).toBeVisible();
	// The same progress the admin console shows — without polling an admin
	// endpoint this account can no longer call.
	await expect.element(screen.getByText('0 of 2 projects')).toBeVisible();
	await screen.getByRole('button', { name: 'Continue' }).click();
	expect(authStore.phase).toBe('anonymous');
	expect(mocks.goto).toHaveBeenCalledWith('/login');
});

test('a wrong password is said in so many words, and nothing is deleted', async () => {
	mocks.del.mockResolvedValue({ data: undefined, error: { code: 'invalid_credentials' } });
	const screen = await render(AccountPreferences);
	await openDialog(screen);
	const dialog = screen.getByRole('alertdialog');
	await dialog.getByLabelText(/Type your email address/).fill('ada@example.org');
	await dialog.getByLabelText('Your password').fill('wrong');
	await dialog.getByRole('button', { name: 'Delete my account' }).click();

	await expect.element(dialog.getByText('That password is not correct.')).toBeVisible();
	await expect.element(screen.getByText('Your account is being deleted')).not.toBeInTheDocument();
});

test('the only administrator is told why they cannot, and offered nothing to press', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		answer(path, { ...PREVIEW, reauthentication: 'authenticator', last_admin: true })
	);
	const screen = await render(AccountPreferences);
	await openDialog(screen);
	const dialog = screen.getByRole('alertdialog');

	await expect.element(dialog.getByText(/You are the only administrator/)).toBeVisible();
	await expect
		.element(dialog.getByRole('button', { name: 'Delete my account' }))
		.not.toBeInTheDocument();
});

test('an account without a password signs in again first', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		answer(path, { ...PREVIEW, reauthentication: 'sign_in', reauthenticated: false })
	);
	const screen = await render(AccountPreferences);
	await openDialog(screen);
	const dialog = screen.getByRole('alertdialog');

	await expect.element(dialog.getByText(/sign in again before you delete/)).toBeVisible();
	await dialog.getByRole('button', { name: 'Sign in again' }).click();
	await expect
		.poll(() => mocks.goto.mock.calls)
		.toEqual([['/login?next=%2Fpreferences%2Faccount']]);
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/logout', {});
});

test('the download asks for the export as a file', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/me/export'
			? {
					data: new Blob(['{}'], { type: 'application/json' }),
					error: undefined,
					response: new Response('{}', {
						headers: { 'content-disposition': 'attachment; filename="ghsci-my-data-20261026.json"' }
					})
				}
			: answer(path)
	);
	const screen = await render(AccountPreferences);
	await screen.getByRole('button', { name: 'Download my data' }).click();

	await expect
		.poll(() => mocks.get.mock.calls)
		.toContainEqual(['/api/v1/auth/me/export', { parseAs: 'blob' }]);
	await expect
		.element(screen.getByRole('link', { name: 'privacy notice' }))
		.toHaveAttribute('href', '/privacy');
});

test('too many downloads in an hour reads as that, not as a failure', async () => {
	mocks.get.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/me/export'
			? {
					data: undefined,
					error: { code: 'rate_limited' },
					response: { ok: false, status: 429 }
				}
			: answer(path)
	);
	const screen = await render(AccountPreferences);
	await screen.getByRole('button', { name: 'Download my data' }).click();

	await expect.element(screen.getByText(/several times in the last hour/)).toBeVisible();
});
