import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	post: vi.fn(),
	goto: vi.fn(),
	clearInvites: vi.fn(),
	toastError: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('#lib/admin/issuedInvites.svelte.js', () => ({
	issuedInvites: { clear: mocks.clearInvites }
}));
vi.mock('svelte-sonner', () => ({ toast: { error: mocks.toastError } }));

import AccountMenu from './AccountMenu.svelte';
import { authStore } from '#lib/stores/auth.svelte.js';

const USER = {
	id: 'u1',
	email: 'ada@example.org',
	display_name: 'Ada',
	role: 'user',
	mfa_required: false
};

beforeEach(() => {
	mocks.post.mockReset();
	mocks.goto.mockReset();
	mocks.clearInvites.mockReset();
	mocks.toastError.mockReset();
	authStore.setUser(USER);
});

async function chooseSignOut(screen: Awaited<ReturnType<typeof render>>): Promise<void> {
	await screen.getByRole('button', { name: 'Account' }).click();
	await screen.getByRole('menuitem', { name: 'Sign out' }).click();
}

test('clears local identity only after the server invalidates the session', async () => {
	mocks.post.mockResolvedValue({ error: undefined, response: { status: 204 } });
	const screen = await render(AccountMenu);
	await chooseSignOut(screen);

	await expect.poll(() => mocks.goto.mock.calls.length).toBe(1);
	expect(authStore.phase).toBe('anonymous');
	expect(mocks.clearInvites).toHaveBeenCalledOnce();
	expect(mocks.goto).toHaveBeenCalledWith('/login');
	expect(mocks.toastError).not.toHaveBeenCalled();
});

test('keeps the authenticated identity recoverable when logout fails', async () => {
	mocks.post.mockResolvedValue({
		error: { code: 'service_unavailable', detail: 'Session service is unavailable.' },
		response: { status: 503 }
	});
	const screen = await render(AccountMenu);
	await chooseSignOut(screen);

	await expect.poll(() => mocks.toastError.mock.calls.length).toBe(1);
	expect(authStore.phase).toBe('authenticated');
	expect(authStore.user?.id).toBe('u1');
	expect(mocks.clearInvites).not.toHaveBeenCalled();
	expect(mocks.goto).not.toHaveBeenCalled();
	expect(mocks.toastError).toHaveBeenCalledWith('Session service is unavailable.');
});

test('the theme choices are a group named by their heading', async () => {
	const screen = await render(AccountMenu);
	await screen.getByRole('button', { name: 'Account' }).click();

	const themes = screen.getByRole('group', { name: 'Theme' });
	await expect.element(themes).toBeInTheDocument();
	await expect.element(themes.getByRole('menuitemradio', { name: 'Dark' })).toBeInTheDocument();
});

test('the privacy notice is one choice away', async () => {
	const screen = await render(AccountMenu);
	await screen.getByRole('button', { name: 'Account' }).click();
	await screen.getByRole('menuitem', { name: 'Privacy notice' }).click();

	expect(mocks.goto).toHaveBeenCalledWith('/privacy');
});
