import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	projects: [{ id: 'p1', codename: 'it_turin_2026_prj', name: 'Turin' }],
	candidates: [{ id: 'u-bob', email: 'bob@example.org', status: 'active' }],
	usersFail: false,
	post: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: (path: string) =>
			Promise.resolve(
				path === '/api/v1/admin/users' && mocks.usersFail
					? { data: undefined, error: {} }
					: path === '/api/v1/admin/users'
						? { data: { items: mocks.candidates }, error: undefined }
						: { data: mocks.projects, error: undefined }
			),
		POST: mocks.post
	}
}));

// The recent-MFA prompt has its own tests; here it must not swallow the call.
vi.mock('#lib/admin/recentMfa.svelte.js', () => ({
	withRecentMfa: (run: () => unknown) => run()
}));

vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import UserProjects from './UserProjects.svelte';

beforeEach(() => {
	mocks.post.mockReset().mockResolvedValue({ data: {}, error: undefined });
});

/** Choose a transfer destination.
 *
 * Focus FIRST: candidates are fetched lazily on focus/pointerdown (the account
 * page knows one user and would otherwise fetch the whole console to fill a
 * dropdown nobody may open), so until they land the only option is the empty
 * "Transfer to…" row and assigning `value` is silently a no-op — which shows up
 * as a Transfer button that never enables. */
async function pickDestination(screen: Awaited<ReturnType<typeof render>>, userId: string) {
	const select = (await screen.getByLabelText('Transfer to').element()) as HTMLSelectElement;
	select.focus();
	await expect.poll(() => select.options.length).toBeGreaterThan(1);
	select.value = userId;
	select.dispatchEvent(new Event('change', { bubbles: true }));
	return select;
}

test('a transfer is confirmed before it happens, then sent once with a key stable per pair', async () => {
	// The regression: a single click moved a project between accounts, while the
	// delete action further down the same page makes you type an email address.
	// The recent-MFA wrapper is not a substitute — it only prompts once the window
	// has lapsed, so inside it the transfer simply fired.
	const screen = await render(UserProjects, { props: { userId: 'u-ada' } });
	// `exact`, because `getByText` is substring + case-insensitive and "Turin"
	// also occurs inside the codename `it_turin_2026_prj` on the line below it.
	await expect.element(screen.getByText('Turin', { exact: true })).toBeInTheDocument();

	await pickDestination(screen, 'u-bob');

	await screen.getByRole('button', { name: 'Transfer' }).click();

	// The dialog is the gate: nothing has been sent yet, and it names both ends of
	// the move rather than asking "are you sure?".
	expect(mocks.post).not.toHaveBeenCalled();
	await expect.element(screen.getByText(/“Turin” moves to bob@example.org/)).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Transfer', exact: true }).last().click();
	await expect.poll(() => mocks.post.mock.calls.length).toBe(1);
	expect(mocks.post.mock.calls[0][1].body).toEqual({ dst_owner_id: 'u-bob' });
	// Stable key: a retry after a timeout resumes the same durable operation
	// rather than starting a second copy of the same upload files.
	expect(mocks.post.mock.calls[0][1].params.header).toEqual({
		'Idempotency-Key': 'admin-transfer:p1:u-bob'
	});
});

test('recipients that could not be read are said so, and asked for again', async () => {
	mocks.usersFail = true;
	const screen = await render(UserProjects, { props: { userId: 'u-ada' } });
	const select = screen.getByLabelText('Transfer to').element() as HTMLSelectElement;
	select.focus();
	await expect
		.element(screen.getByText('Could not load the accounts to transfer to.'))
		.toBeInTheDocument();

	mocks.usersFail = false;
	select.blur();
	select.focus();
	await expect.poll(() => select.options.length).toBeGreaterThan(1);
	expect(screen.getByText(/Could not load the accounts/).elements()).toHaveLength(0);
});
