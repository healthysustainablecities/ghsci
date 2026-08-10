import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	users: [
		{
			id: 'u-self',
			email: 'admin@example.org',
			display_name: null,
			role: 'admin',
			status: 'active',
			last_login_at: '2026-08-01T10:00:00Z'
		},
		{
			id: 'u-ada',
			email: 'ada@example.org',
			display_name: null,
			role: 'member',
			status: 'active',
			last_login_at: null
		}
	],
	patch: vi.fn(),
	del: vi.fn()
}));

vi.mock('$lib/api/client', () => ({
	api: {
		GET: () => Promise.resolve({ data: mocks.users, error: undefined }),
		PATCH: mocks.patch,
		DELETE: mocks.del,
		POST: vi.fn()
	}
}));

vi.mock('$lib/stores/auth.svelte', () => ({
	authStore: { user: { id: 'u-self' }, isAdmin: true }
}));

import UsersPanel from './UsersPanel.svelte';

beforeEach(() => {
	mocks.patch.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.del
		.mockReset()
		.mockResolvedValue({ data: { operation_id: 'op-1', status: 'frozen' }, error: undefined });
});

test('an administrator cannot act on their own row', async () => {
	// A courtesy, not the enforcement — the server refuses self-deletion and
	// the last active administrator regardless. But offering a button that is
	// certain to 409 is just a worse error message.
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('(you)')).toBeInTheDocument();
	const rows = screen.container.querySelectorAll('tbody tr');
	const selfRow = rows[0];
	for (const button of selfRow.querySelectorAll('button')) {
		expect(button).toBeDisabled();
	}
});

test('deleting requires typing the address, and sends it as confirmation', async () => {
	// The one action with no undo. A row in a table is not something anybody
	// can sanity-check, so the address is typed and echoed to the server.
	const screen = render(UsersPanel);
	// The list loads asynchronously; wait for the row before reaching into the
	// DOM, or `rows[1]` is undefined and the failure reads as a missing button.
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	const rows = screen.container.querySelectorAll('tbody tr');
	const deleteButton = rows[1].querySelectorAll('button')[2];
	await deleteButton.click();

	await expect.element(screen.getByText(/cannot be undone/)).toBeInTheDocument();
	// The confirm stays disabled until the exact address is typed.
	const confirm = screen.getByRole('button', { name: 'Delete account' });
	await expect.element(confirm).toBeDisabled();

	await screen.getByRole('textbox').fill('ada@example.org');
	await confirm.click();

	expect(mocks.del).toHaveBeenCalledWith('/api/v1/admin/users/{user_id}', {
		params: { path: { user_id: 'u-ada' } },
		body: { confirm_email: 'ada@example.org' }
	});
});

test('disable sends only the status it changes', async () => {
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.container.querySelectorAll('tbody tr')[1].querySelectorAll('button')[0].click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ status: 'disabled' });
});

test('promote sends only the role it changes', async () => {
	// Its own test rather than a second click in the one above: the first call
	// reloads the list, and racing the reload only proves the test is patient.
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.container.querySelectorAll('tbody tr')[1].querySelectorAll('button')[1].click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ role: 'admin' });
});
