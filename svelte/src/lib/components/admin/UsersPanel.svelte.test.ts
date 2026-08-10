import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	page: {
		items: [
			{
				id: 'u-self',
				email: 'admin@example.org',
				display_name: null,
				role: 'admin',
				status: 'active',
				created_at: '2026-07-01T09:00:00Z',
				last_login_at: '2026-08-01T10:00:00Z',
				totp_confirmed: true
			},
			{
				id: 'u-ada',
				email: 'ada@example.org',
				display_name: null,
				role: 'member',
				status: 'active',
				created_at: '2026-07-02T09:00:00Z',
				last_login_at: null,
				totp_confirmed: false
			}
		],
		next_cursor: null as string | null
	},
	projects: [] as { id: string; codename: string; name: string }[],
	patch: vi.fn(),
	del: vi.fn()
}));

vi.mock('$lib/api/client', () => ({
	api: {
		// Path-aware: the panel reads the user page AND, once a row is expanded,
		// that user's projects. One catch-all mock returning the user list would
		// make the projects panel render users.
		GET: (path: string) =>
			Promise.resolve(
				path.endsWith('/projects')
					? { data: mocks.projects, error: undefined }
					: { data: mocks.page, error: undefined }
			),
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
	mocks.projects = [];
	mocks.patch.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.del
		.mockReset()
		.mockResolvedValue({ data: { operation_id: 'op-1', status: 'frozen' }, error: undefined });
});

// Buttons are selected BY NAME, never by index. An index-based selector silently
// retargets the moment a button is added to the row — which is exactly what
// happened when "Projects" landed in front of the other three.
function rowButton(screen: ReturnType<typeof render>, row: number, name: string | RegExp) {
	const buttons = screen.container.querySelectorAll('tbody tr')[row].querySelectorAll('button');
	const match = [...buttons].find((button) =>
		typeof name === 'string'
			? button.textContent?.trim() === name
			: name.test(button.textContent ?? '')
	);
	expect(match, `no “${name}” button in row ${row}`).toBeTruthy();
	return match!;
}

test('an administrator cannot act on their own row', async () => {
	// A courtesy, not the enforcement — the server refuses self-deletion and
	// the last active administrator regardless. But offering a button that is
	// certain to 409 is just a worse error message.
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('(you)')).toBeInTheDocument();
	for (const name of ['Disable', 'Demote', 'Delete']) {
		expect(rowButton(screen, 0, name)).toBeDisabled();
	}
	// Reading your own projects is not one of them: it destroys nothing.
	expect(rowButton(screen, 0, 'Projects')).not.toBeDisabled();
});

test('an administrator without confirmed TOTP is flagged', async () => {
	// `require_admin` refuses an administrator who has not enrolled, so such a
	// row looks like a working administrator and is not one.
	mocks.page.items[1].role = 'admin';
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
	await expect.element(screen.getByText('no TOTP')).toBeInTheDocument();
	mocks.page.items[1].role = 'member';
});

test('deleting requires typing the address, and sends it as confirmation', async () => {
	// The one action with no undo. A row in a table is not something anybody
	// can sanity-check, so the address is typed and echoed to the server.
	const screen = render(UsersPanel);
	// The list loads asynchronously; wait for the row before reaching into the
	// DOM, or the row is undefined and the failure reads as a missing button.
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await rowButton(screen, 1, 'Delete').click();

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

	await rowButton(screen, 1, 'Disable').click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ status: 'disabled' });
});

test('promote sends only the role it changes', async () => {
	// Its own test rather than a second click in the one above: the first call
	// reloads the list, and racing the reload only proves the test is patient.
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await rowButton(screen, 1, 'Promote').click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ role: 'admin' });
});

test('the project list says plainly what deleting the account would destroy', async () => {
	// The decision this panel exists for: "close this account" and "close this
	// account and its two projects" are not the same decision.
	mocks.projects = [
		{ id: 'p-1', codename: 'las-palmas', name: 'Las Palmas' },
		{ id: 'p-2', codename: 'valencia', name: 'Valencia' }
	];
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await rowButton(screen, 1, 'Projects').click();

	await expect.element(screen.getByText(/deletes all 2 projects/)).toBeInTheDocument();
	await expect.element(screen.getByText('Las Palmas')).toBeInTheDocument();
});
