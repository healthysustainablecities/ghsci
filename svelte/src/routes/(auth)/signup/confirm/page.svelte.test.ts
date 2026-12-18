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

beforeEach(() => {
	for (const m of Object.values(mocks)) m.mockReset();
	history.replaceState(null, '', '/signup/confirm#token=abc123');
});

test('makes no request on load', async () => {
	const screen = await render(Page);
	await expect.element(screen.getByRole('button', { name: 'Confirm my account' })).toBeVisible();
	await expect.element(screen.getByText('Confirm your account')).toBeVisible();
	expect(mocks.post).not.toHaveBeenCalled();
	expect(location.hash).toBe('');
});

test('the button posts the token, welcomes, and goes home', async () => {
	mocks.post.mockResolvedValue({
		data: { email: 'ada@example.org', mfa_required: false },
		response: { status: 200 }
	});
	const screen = await render(Page);
	await screen.getByRole('button', { name: 'Confirm my account' }).click();
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/signup/confirm', {
		body: { token: 'abc123' }
	});
	await expect.poll(() => mocks.goto.mock.calls).toEqual([['/']]);
	expect(mocks.success).toHaveBeenCalledWith('Welcome to GHSCI', {
		description: "Your account is ready. You're signed in as ada@example.org."
	});
});

test('404 shows the invalid-link copy with both links', async () => {
	mocks.post.mockResolvedValue({
		error: { status: 404, detail: 'x' },
		response: { status: 404 }
	});
	const screen = await render(Page);
	await screen.getByRole('button', { name: 'Confirm my account' }).click();
	await expect
		.element(
			screen.getByText(
				'This link has expired or was already used. If you already confirmed, sign in with your email and password. Otherwise, create your account again.'
			)
		)
		.toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'Sign in' }))
		.toHaveAttribute('href', '/login');
	await expect
		.element(screen.getByRole('link', { name: 'Create account' }))
		.toHaveAttribute('href', '/login?tab=create-account');
});

test('a missing token shows the failure copy and no button', async () => {
	history.replaceState(null, '', '/signup/confirm');
	const screen = await render(Page);
	await expect.element(screen.getByText(/This link has expired or was already used/)).toBeVisible();
	await expect
		.element(screen.getByRole('button', { name: 'Confirm my account' }))
		.not.toBeInTheDocument();
});
