import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	post: vi.fn(),
	goto: vi.fn(),
	success: vi.fn(),
	setUser: vi.fn()
}));
vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('svelte-sonner', () => ({ toast: { success: mocks.success } }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ authStore: { setUser: mocks.setUser } }));

import Page from './+page.svelte';

const PASSWORD = 'a-long-enough-passphrase-42';

beforeEach(() => {
	for (const m of Object.values(mocks)) m.mockReset();
	history.replaceState(null, '', '/reset-password');
});

test('asks for the address and says to check the mailbox', async () => {
	mocks.post.mockResolvedValue({ data: { status: 'accepted' }, response: { status: 202 } });
	const screen = await render(Page);
	await screen.getByLabelText('Email').fill(' ada@example.org ');
	await screen.getByRole('button', { name: 'Send reset link' }).click();
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/password-reset', {
		body: { email: 'ada@example.org' }
	});
	await expect.element(screen.getByText('Check your email')).toBeVisible();

	// The mailed link opened in this same tab changes only the fragment.
	location.hash = '#token=abc.1.def';
	await expect.element(screen.getByLabelText('New password')).toBeVisible();
	expect(location.hash).toBe('');
});

test('a mailed link sets the password, only when asked to', async () => {
	history.replaceState(null, '', '/reset-password#token=abc.1.def');
	const user = { email: 'ada@example.org', mfa_required: false };
	mocks.post.mockResolvedValue({ data: user, response: { status: 200 } });
	const screen = await render(Page);
	await expect.element(screen.getByText('Choose a new password')).toBeVisible();
	expect(mocks.post).not.toHaveBeenCalled();
	expect(location.hash).toBe('');

	await screen.getByLabelText('New password').fill(PASSWORD);
	await screen.getByRole('button', { name: 'Save and sign in' }).click();
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/password-reset/confirm', {
		body: { token: 'abc.1.def', password: PASSWORD }
	});
	await expect.poll(() => mocks.goto.mock.calls).toEqual([['/']]);
	expect(mocks.setUser).toHaveBeenCalledWith(user);
});

test('an administrator goes on to the authenticator step', async () => {
	history.replaceState(null, '', '/reset-password#token=abc.1.def');
	mocks.post.mockResolvedValue({ data: { mfa_required: true }, response: { status: 200 } });
	const screen = await render(Page);
	await screen.getByLabelText('New password').fill(PASSWORD);
	await screen.getByRole('button', { name: 'Save and sign in' }).click();
	await expect.poll(() => mocks.goto.mock.calls).toEqual([['/login']]);
	expect(mocks.success).not.toHaveBeenCalled();
});

test('a dead link offers a new one', async () => {
	history.replaceState(null, '', '/reset-password#token=abc.1.def');
	mocks.post.mockResolvedValue({ error: {}, response: { status: 404 } });
	const screen = await render(Page);
	await screen.getByLabelText('New password').fill(PASSWORD);
	await screen.getByRole('button', { name: 'Save and sign in' }).click();
	await expect.element(screen.getByText(/expired or was already used/)).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Send reset link' })).toBeVisible();
});

test('a dropped connection keeps the link and lets the person retry', async () => {
	history.replaceState(null, '', '/reset-password#token=abc.1.def');
	mocks.post.mockRejectedValue(new TypeError('Failed to fetch'));
	const screen = await render(Page);
	await screen.getByLabelText('New password').fill(PASSWORD);
	const save = screen.getByRole('button', { name: 'Save and sign in' });
	await save.click();
	await expect.element(screen.getByText('Something went wrong. Please try again.')).toBeVisible();
	await expect.element(save).toBeEnabled();
});
