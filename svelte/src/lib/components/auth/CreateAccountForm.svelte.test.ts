import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));

import CreateAccountForm from './CreateAccountForm.svelte';

beforeEach(() => mocks.post.mockReset());

test('renders the fields and the hint', async () => {
	const screen = await render(CreateAccountForm);
	await expect.element(screen.getByLabelText('Email')).toBeVisible();
	await expect.element(screen.getByLabelText('Choose a password')).toBeVisible();
	await expect.element(screen.getByText('At least 15 characters.')).toBeVisible();
	await expect
		.element(
			screen.getByText(
				"Invited? You'll get an email to confirm. Not invited yet? An administrator will review your request."
			)
		)
		.toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Create account' })).toBeVisible();
});

test('a short password is refused inline without a request', async () => {
	const screen = await render(CreateAccountForm);
	await screen.getByLabelText('Email').fill('ada@example.org');
	await screen.getByLabelText('Choose a password').fill('short');
	await screen.getByRole('button', { name: 'Create account' }).click();
	await expect.element(screen.getByText('Password must be at least 15 characters.')).toBeVisible();
	expect(mocks.post).not.toHaveBeenCalled();
});

test('an invalid email is refused inline without a request', async () => {
	const screen = await render(CreateAccountForm);
	await screen.getByLabelText('Email').fill('nope');
	await screen.getByLabelText('Choose a password').fill('a-long-enough-passphrase');
	await screen.getByRole('button', { name: 'Create account' }).click();
	await expect.element(screen.getByText('Enter a valid email address.')).toBeVisible();
	expect(mocks.post).not.toHaveBeenCalled();
});

test('202 shows the check-your-email panel', async () => {
	mocks.post.mockResolvedValue({ data: { status: 'accepted' }, response: { status: 202 } });
	const screen = await render(CreateAccountForm);
	await screen.getByLabelText('Email').fill('ada@example.org');
	await screen.getByLabelText('Choose a password').fill('a-long-enough-passphrase');
	await screen.getByRole('button', { name: 'Create account' }).click();
	expect(mocks.post).toHaveBeenCalledWith('/api/v1/auth/signup', {
		body: { email: 'ada@example.org', password: 'a-long-enough-passphrase', company: null }
	});
	await expect
		.element(
			screen.getByText(
				"If ada@example.org is approved, we've sent it a link to confirm your account. If it already has an account, we've sent it an email about signing in. Otherwise an administrator will review your request."
			)
		)
		.toBeVisible();
});

test('400 shows the server password problem', async () => {
	mocks.post.mockResolvedValue({
		error: { status: 400, detail: 'That password appears in a breach list.' },
		response: { status: 400 }
	});
	const screen = await render(CreateAccountForm);
	await screen.getByLabelText('Email').fill('ada@example.org');
	await screen.getByLabelText('Choose a password').fill('a-long-enough-passphrase');
	await screen.getByRole('button', { name: 'Create account' }).click();
	await expect.element(screen.getByText('That password appears in a breach list.')).toBeVisible();
});
