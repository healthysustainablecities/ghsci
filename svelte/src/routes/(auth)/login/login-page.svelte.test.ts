import { userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

const { goto, current } = vi.hoisted(() => ({
	goto: vi.fn(),
	current: { url: new URL('http://localhost/login?next=/no-such-page') }
}));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({
	page: {
		get url() {
			return current.url;
		}
	}
}));
// SvelteKit's own route table, reduced to the one route this test needs to miss.
vi.mock('$app/paths', () => ({
	match: async (url: string) => (url === '/' ? { id: '/', params: {} } : null)
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: { providers: ['google', 'github'] } }),
		POST: vi.fn().mockResolvedValue({ data: { email: 'a@b.c', mfa_required: false } })
	}
}));

import LoginPage from './+page.svelte';

test('signing in with a `next` that matches no route lands on the projects list', async () => {
	// SvelteKit 3's `goto` rejects such an address, which left the visitor
	// signed in but stuck on this form.
	const screen = await render(LoginPage);

	await screen.getByLabelText('Email').fill('a@b.c');
	await screen.getByLabelText('Password', { exact: true }).fill('correct horse');
	await userEvent.keyboard('{Enter}');

	await expect.poll(() => goto.mock.calls).toEqual([['/']]);
});

test('the provider buttons come first, with the hint, above the password form', async () => {
	current.url = new URL('http://localhost/login');
	const screen = await render(LoginPage);

	const google = screen.getByTestId('oauth-google');
	await expect.element(google).toBeVisible();
	await expect
		.element(screen.getByText('Use the email address your invitation was sent to.'))
		.toBeVisible();
	const a = google.element();
	const b = screen.getByLabelText('Email').element();
	expect(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test('a not_approved refusal explains itself and offers Try again to the same provider', async () => {
	current.url = new URL('http://localhost/login?error=not_approved&provider=google');
	const screen = await render(LoginPage);

	await expect.element(screen.getByText(/isn't approved for this portal/)).toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'Try again' }))
		.toHaveAttribute('href', '/api/v1/auth/oauth/google/start?next=%2F');
});

test('a `next` with a backslash or a control character is not followed', async () => {
	for (const next of ['/%5Cevil.com', '/%09/evil.com', '//evil.com']) {
		current.url = new URL(`http://localhost/login?error=not_approved&provider=google&next=${next}`);
		const screen = await render(LoginPage);
		await expect
			.element(screen.getByRole('link', { name: 'Try again' }))
			.toHaveAttribute('href', '/api/v1/auth/oauth/google/start?next=%2F');
		await screen.unmount();
	}
});

test('an unrecognised provider gets the message but no Try again link', async () => {
	current.url = new URL('http://localhost/login?error=not_approved&provider=evil');
	const screen = await render(LoginPage);

	await expect.element(screen.getByText(/isn't approved for this portal/)).toBeVisible();
	await expect.element(screen.getByRole('link', { name: 'Try again' })).not.toBeInTheDocument();
});

test('signup=true offers Create account instead of Request access', async () => {
	const { api } = await import('#lib/api/client.js');
	vi.mocked(api.GET).mockResolvedValue({
		data: { providers: [], signup: true }
	} as never);
	current.url = new URL('http://localhost/login');
	const screen = await render(LoginPage);
	await expect.element(screen.getByRole('radio', { name: 'Create account' })).toBeVisible();
	await expect
		.element(screen.getByRole('radio', { name: 'Request access' }))
		.not.toBeInTheDocument();
	await expect.element(screen.getByRole('radio', { name: 'Sign in' })).toBeVisible();
});

test('signup=false (or a failed lookup) keeps Request access', async () => {
	const { api } = await import('#lib/api/client.js');
	vi.mocked(api.GET).mockResolvedValue({ error: {} } as never);
	current.url = new URL('http://localhost/login');
	const screen = await render(LoginPage);
	await expect.element(screen.getByRole('radio', { name: 'Request access' })).toBeVisible();
	await expect
		.element(screen.getByRole('radio', { name: 'Create account' }))
		.not.toBeInTheDocument();
});

test('the second tab clicked before the lookup resolves follows the answer', async () => {
	const { api } = await import('#lib/api/client.js');
	let answer: (value: unknown) => void = () => {};
	vi.mocked(api.GET).mockReturnValue(new Promise((resolve) => (answer = resolve)) as never);
	current.url = new URL('http://localhost/login');
	const screen = await render(LoginPage);
	await screen.getByRole('radio', { name: 'Request access' }).click();

	answer({ data: { providers: [], signup: true } });

	await expect.element(screen.getByLabelText('Choose a password')).toBeVisible();
});

test('a refused sign-in points at the confirmation email and the reset page', async () => {
	const { api } = await import('#lib/api/client.js');
	vi.mocked(api.GET).mockResolvedValue({ data: { providers: [], signup: true } } as never);
	vi.mocked(api.POST).mockResolvedValue({ error: {}, response: { status: 401 } } as never);
	current.url = new URL('http://localhost/login');
	const screen = await render(LoginPage);
	await expect
		.element(screen.getByRole('link', { name: 'Forgot password?' }))
		.toHaveAttribute('href', '/reset-password');

	await screen.getByLabelText('Email').fill('a@b.c');
	const field = screen.getByLabelText('Password', { exact: true });
	await field.fill('wrong');
	await expect.element(field).toHaveAttribute('type', 'password');
	await screen.getByRole('button', { name: 'Show password' }).click();
	await expect.element(field).toHaveAttribute('type', 'text');
	await expect.element(field).toHaveValue('wrong');
	await field.click();
	await userEvent.keyboard('{Enter}');

	await expect.element(screen.getByText('Incorrect email or password.')).toBeVisible();
	await expect.element(screen.getByText(/First open the confirmation email/)).toBeVisible();

	await screen.getByRole('radio', { name: 'Create account' }).click();
	await expect.element(screen.getByText('Incorrect email or password.')).not.toBeInTheDocument();
});
