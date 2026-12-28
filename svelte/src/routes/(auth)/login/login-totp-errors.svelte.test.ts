import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

import { authStore } from '#lib/stores/auth.svelte.js';

const mocks = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/login') } }));
vi.mock('$app/paths', () => ({ match: async () => null }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: vi.fn().mockResolvedValue({ data: { providers: [] } }), POST: mocks.post }
}));

import LoginPage from './+page.svelte';

const ADMIN = { id: 'u-1', email: 'a@b.c', role: 'admin', mfa_required: true };
// The server's answers at the review commit (tests/e2e probe).
const ENROLLED = { response: { status: 409 }, error: { status: 409, code: 'conflict' } };
const NO_SESSION = {
	response: { status: 401 },
	error: { status: 401, code: 'invalid_credentials', detail: 'Sign in to continue.' }
};
const LOCKED = {
	response: { status: 429 },
	error: { status: 429, code: 'rate_limited', title: 'Too many requests' }
};

beforeEach(() => {
	mocks.post.mockReset();
	authStore.clear();
});

test('a locked-out code step says to wait, not that the code is wrong', async () => {
	// After 12 wrong codes every further one is a 429 for 30 s, the right code
	// included. "That code is not valid." then sends the administrator to
	// re-scan a QR that was fine.
	authStore.setUser(ADMIN as never);
	mocks.post.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/totp/enroll' ? ENROLLED : LOCKED
	);
	const screen = await render(LoginPage);
	await screen.getByLabelText('Authentication code').fill('123456');
	await screen.getByRole('button', { name: 'Verify' }).click();
	await expect.element(screen.getByText(/Too many attempts/)).toBeVisible();
	expect(screen.getByText('That code is not valid.').elements()).toHaveLength(0);
});

test('a code step with no session behind it goes back to the password', async () => {
	// The pending session is gone (expired, or signed out in another tab): no
	// code can ever be accepted, so the form that asks for one is a dead end.
	authStore.setUser(ADMIN as never);
	mocks.post.mockResolvedValue(NO_SESSION);
	const screen = await render(LoginPage);
	await expect.element(screen.getByLabelText('Email')).toBeVisible();
	await expect.element(screen.getByText(/sign in again/i)).toBeVisible();
	expect(screen.getByLabelText('Authentication code').elements()).toHaveLength(0);
});

test('a reload of /login mid-challenge resumes at the code step', async () => {
	// On a direct load the page mounts before /auth/me has answered, so the
	// phase is not yet `pending_mfa` when onMount looks at it.
	mocks.post.mockResolvedValue(ENROLLED);
	authStore.phase = 'unknown';
	const screen = await render(LoginPage);
	authStore.setUser(ADMIN as never);
	await expect.element(screen.getByLabelText('Authentication code')).toBeVisible();
});

test('signing in with a password asks for the authenticator setup once', async () => {
	// Each enrolment call replaces the secret, so a second one would make the
	// QR code on screen a dead one.
	mocks.post.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/login' ? { data: ADMIN, response: { status: 200 } } : ENROLLED
	);
	const screen = await render(LoginPage);
	await screen.getByLabelText('Email').fill('a@b.c');
	await screen.getByLabelText('Password', { exact: true }).fill('correct horse');
	await screen.getByRole('button', { name: 'Sign in', exact: true }).last().click();
	await expect.element(screen.getByLabelText('Authentication code')).toBeVisible();
	expect(
		mocks.post.mock.calls.filter(([path]) => path === '/api/v1/auth/totp/enroll')
	).toHaveLength(1);
});

test('a wrong recovery code is said at its field', async () => {
	authStore.setUser(ADMIN as never);
	mocks.post.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/totp/enroll' ? ENROLLED : NO_SESSION
	);
	const screen = await render(LoginPage);
	await screen.getByRole('button', { name: 'Use a recovery code instead' }).click();
	const field = screen.getByLabelText('Recovery code');
	await field.fill('abcd');
	await screen.getByRole('button', { name: 'Verify' }).click();
	await expect.element(field).toHaveAccessibleDescription('That recovery code is not valid.');
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
});

test('going back to the password ends the pending session', async () => {
	authStore.setUser(ADMIN as never);
	mocks.post.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/logout' ? { response: { status: 204 } } : ENROLLED
	);
	const screen = await render(LoginPage);
	await screen.getByRole('button', { name: 'Back to sign in' }).click();
	await expect.element(screen.getByLabelText('Email')).toBeVisible();
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/logout', {});
	expect(authStore.phase).toBe('anonymous');
});

test('a sign-out that fails stays at the code step and says so', async () => {
	authStore.setUser(ADMIN as never);
	mocks.post.mockImplementation(async (path: string) =>
		path === '/api/v1/auth/logout' ? { error: {}, response: { status: 503 } } : ENROLLED
	);
	const screen = await render(LoginPage);
	await screen.getByRole('button', { name: 'Back to sign in' }).click();
	await expect.element(screen.getByRole('alert')).toBeVisible();
	await expect.element(screen.getByLabelText('Authentication code')).toBeVisible();
	expect(authStore.phase).toBe('pending_mfa');
});
