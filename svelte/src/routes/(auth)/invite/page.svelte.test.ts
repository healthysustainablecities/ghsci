import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ post: vi.fn(), goto: vi.fn(), setUser: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ authStore: { setUser: mocks.setUser } }));
vi.mock('#lib/components/auth/ProviderButtons.svelte', async () => ({
	default: (await import('#lib/components/ui/label/index.js')).Label
}));

import Page from './+page.svelte';

const PASSWORD = 'passwordpassword';
const PROBE = {
	data: { email: 'ada@example.org', existing_account: false },
	response: { status: 200 }
};

/** Open a good invite, type a password twice and submit; `accept` is the
 *  server's answer to the second POST. */
async function submitWith(accept: unknown) {
	history.replaceState(null, '', '/invite#token=abc.1.def');
	mocks.post.mockResolvedValueOnce(PROBE).mockResolvedValueOnce(accept);
	const screen = await render(Page);
	await screen.getByLabelText('Password', { exact: true }).fill(PASSWORD);
	await screen.getByLabelText('Confirm password').fill(PASSWORD);
	await screen.getByRole('button', { name: 'Create account' }).click();
	return screen;
}

beforeEach(() => {
	for (const m of Object.values(mocks)) m.mockReset();
});

test('a refused password says why, and does not send the person for a new invite', async () => {
	// The server's real answer (tests/e2e, review commit): the invite is still
	// good after this 400, so "ask for a new one" is the wrong instruction.
	const screen = await submitWith({
		error: {
			status: 400,
			code: 'password_policy',
			title: 'Password does not meet the policy',
			detail: 'that password appears in a list of commonly used passwords; choose another'
		},
		response: { status: 400 }
	});
	await expect.element(screen.getByText(/commonly used passwords/)).toBeVisible();
	expect(screen.getByText(/may have expired/).elements()).toHaveLength(0);
	// The form is still there to try another password with the same link.
	await expect.element(screen.getByRole('button', { name: 'Create account' })).toBeEnabled();
});

test('too many attempts reads as a wait, not as a dead invite', async () => {
	const screen = await submitWith({
		error: { status: 429, code: 'rate_limited', title: 'Too many requests' },
		response: { status: 429 }
	});
	await expect.element(screen.getByText(/Too many attempts/)).toBeVisible();
	expect(screen.getByText(/may have expired/).elements()).toHaveLength(0);
});

test('a spent invite still says to ask for a new one', async () => {
	const screen = await submitWith({
		error: {
			status: 400,
			code: 'invalid_token',
			detail:
				'This invite link is not valid. It may have expired or already been used; ask an administrator for a new one.'
		},
		response: { status: 400 }
	});
	await expect.element(screen.getByText(/for a new one/)).toBeVisible();
});

test('the page is named, and two different passwords are said at the second field', async () => {
	history.replaceState(null, '', '/invite#token=abc.1.def');
	mocks.post.mockResolvedValueOnce(PROBE);
	const screen = await render(Page);
	await screen.getByLabelText('Password', { exact: true }).fill(PASSWORD);
	const confirm = screen.getByLabelText('Confirm password');
	await confirm.fill('another-password');
	await screen.getByRole('button', { name: 'Create account' }).click();
	await expect.element(confirm).toHaveAccessibleDescription('Passwords do not match.');
	expect(mocks.post).toHaveBeenCalledTimes(1); // the probe alone
	expect(document.title).toBe('GHSCI — Create your account');
});
