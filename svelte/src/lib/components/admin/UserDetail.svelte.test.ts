import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

import { resetRoute, routeState } from '#lib/admin/routeMock.svelte.js';

const mocks = vi.hoisted(() => ({
	detail: {} as Record<string, unknown>,
	getError: undefined as unknown,
	patch: vi.fn(),
	del: vi.fn()
}));

vi.mock('$app/state', () => ({
	get page() {
		return routeState;
	}
}));
vi.mock('$app/navigation', async () => ({
	goto: (await import('#lib/admin/routeMock.svelte.js')).gotoMock
}));

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: (path: string) =>
			Promise.resolve(
				path.endsWith('/projects')
					? { data: [], error: undefined }
					: { data: mocks.detail, error: mocks.getError }
			),
		PATCH: mocks.patch,
		DELETE: mocks.del,
		POST: vi.fn()
	}
}));

vi.mock('#lib/stores/auth.svelte.js', () => ({
	authStore: { user: { id: 'u-self' }, isAdmin: true }
}));

import { QueryClient } from '@tanstack/svelte-query';
import { queryKeys } from '#lib/api/queryKeys.js';
import ClientHarness from './ClientHarness.svelte';
import UserDetail from './UserDetail.svelte';

let client: QueryClient;

/** The <dd> paired with a given <dt>. A bare text query is useless here:
 * "2" and "—" both occur in several cells, and which one is asserted
 * should not depend on document order. */
function stat(screen: Awaited<ReturnType<typeof render>>, label: string): string {
	const terms = [...screen.container.querySelectorAll('dt')];
	const term = terms.find((dt) => dt.textContent?.trim() === label);
	expect(term, `no “${label}” term`).toBeTruthy();
	return term!.nextElementSibling?.textContent?.trim() ?? '';
}

function user(over: Record<string, unknown> = {}) {
	return {
		id: 'u-ada',
		email: 'ada@example.org',
		display_name: 'Ada Lovelace',
		role: 'member',
		status: 'active',
		email_verified: true,
		created_at: '2026-07-02T09:00:00Z',
		last_login_at: '2026-08-01T10:00:00Z',
		totp_confirmed: false,
		deletion_stage: null,
		usage: { projects_owned: 2, workflow_runs: 7, last_run_at: '2026-08-02T10:00:00Z' },
		...over
	};
}

beforeEach(() => {
	client = new QueryClient();
	resetRoute();
	mocks.getError = undefined;
	mocks.detail = { user: user(), oauth_providers: [], projects_partial: false };
	mocks.patch.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.del
		.mockReset()
		.mockResolvedValue({ data: { operation_id: 'op-1', status: 'frozen' }, error: undefined });
});

test('unavailable project counts render as unknown, never as zero', async () => {
	mocks.detail = {
		user: user({ usage: { projects_owned: null, workflow_runs: 7, last_run_at: null } }),
		oauth_providers: [],
		projects_partial: true
	};
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });
	await expect.element(screen.getByText(/project counts are unavailable/i)).toBeInTheDocument();

	// Unknown, not zero: the account may well own projects nobody could count.
	expect(stat(screen, 'Projects owned')).toBe('—');
	// The gate is DuckDB-only, so run activity is untouched by the degradation.
	expect(stat(screen, 'Workflow runs')).toBe('7');
});

test('the storage breakdown says what the total is made of', async () => {
	// `UserDetailOut.storage` has been on the wire since PR3 and this page was
	// dropping it: an administrator asking "what is this account holding" got one
	// number and no way to see what it consisted of.
	mocks.detail = {
		user: user(),
		oauth_providers: [],
		projects_partial: false,
		storage: {
			total_bytes: 3_221_225_472,
			uploads_bytes: 1_073_741_824,
			project_data_bytes: 2_147_483_648,
			artifacts_bytes: 0,
			measured_at: '2026-08-09T14:32:00Z'
		}
	};
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });

	// Anchored on the total, not on 'Uploads': `getByText` is case-insensitive
	// and the danger zone's copy ends '…data and uploads'.
	await expect.element(screen.getByText('3.0 GB')).toBeInTheDocument();
	expect(stat(screen, 'Uploads')).toBe('1.0 GB');
	expect(stat(screen, 'Project data')).toBe('2.0 GB');
	// Zero is a MEASURED zero here — the sweep walked this account and found no
	// artifacts — unlike the em dash that means nobody has walked it.
	expect(stat(screen, 'Artifacts')).toBe('0 B');
});

test('the usage figures are the ones the row showed, and unmeasured storage is not zero', async () => {
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });
	await expect.element(screen.getByText('Projects owned')).toBeInTheDocument();
	expect(stat(screen, 'Projects owned')).toBe('2');
	expect(stat(screen, 'Workflow runs')).toBe('7');

	// No sweep has run. `0 B` would read as "this account holds nothing", which
	// is the one conclusion the absence of a measurement cannot support.
	await expect.element(screen.getByText(/Not measured/)).toBeInTheDocument();
	expect(stat(screen, 'Storage')).toBe('—');
});

test('the breadcrumb carries the filters the administrator arrived with', async () => {
	// Back has to return to the view they left, not to an unfiltered page one.
	resetRoute('http://localhost/admin/users/u-ada?role=admin&q=ada');
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });

	const crumb = screen.getByRole('link', { name: 'Users' });
	await expect.element(crumb).toBeInTheDocument();
	expect((await crumb.element()).getAttribute('href')).toBe('/admin?role=admin&q=ada');
});

test('the sign-in method names the linked providers', async () => {
	// "How do I actually lock this person out" — a password reset is not enough
	// if the account also has SSO.
	mocks.detail = { user: user(), oauth_providers: ['google'], projects_partial: false };
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });

	await expect.element(screen.getByText(/Password and google/)).toBeInTheDocument();
});

test('deleting is separated from the reversible actions and needs the typed address', async () => {
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });
	// Was `getByText('Danger zone')`, until that heading was dropped. What makes
	// this section separate is not the label but the warning it carries — the
	// other actions here are all reversible and this one is not — so assert THAT
	// rather than delete the check along with the heading.
	await expect.element(screen.getByText(/cannot be undone or cancelled/)).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Delete account' }).click();
	// Scoped to the dialog: the box's trigger carries the same name, so an
	// unscoped query matches both the moment the dialog opens.
	const confirm = screen.getByRole('alertdialog').getByRole('button', { name: 'Delete account' });
	await expect.element(confirm).toBeDisabled();

	await screen.getByRole('alertdialog').getByRole('textbox').fill('ada@example.org');
	await confirm.click();

	expect(mocks.del).toHaveBeenCalledWith('/api/v1/admin/users/{user_id}', {
		params: { path: { user_id: 'u-ada' } },
		body: { confirm_email: 'ada@example.org' }
	});
});

test('an administrator cannot act on their own account', async () => {
	// Same courtesy as the table: the server refuses self-deletion regardless,
	// but a button certain to 409 is just a worse error message.
	mocks.detail = { user: user({ id: 'u-self' }), oauth_providers: [], projects_partial: false };
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-self' });

	await expect.element(screen.getByRole('button', { name: 'Delete account' })).toBeDisabled();
	await expect.element(screen.getByText(/revoke your session mid-operation/)).toBeInTheDocument();
});

test('an administrator without confirmed TOTP is called out', async () => {
	mocks.detail = {
		user: user({ role: 'admin', totp_confirmed: false }),
		oauth_providers: [],
		projects_partial: false
	};
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });

	await expect
		.element(screen.getByText(/every admin route refuses this account/))
		.toBeInTheDocument();
});

test('a change here makes the users table read again', async () => {
	client.setQueryData(queryKeys.adminUsers(), { rows: [] });
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });
	await screen.getByRole('button', { name: 'Disable account' }).click();

	await expect.poll(() => client.getQueryState(queryKeys.adminUsers())?.isInvalidated).toBe(true);
});

test('an account that could not be read offers Try again', async () => {
	mocks.getError = {};
	const detail = mocks.detail;
	mocks.detail = undefined as never;
	const screen = await render(ClientHarness, { client, component: UserDetail, userId: 'u-ada' });
	await expect.element(screen.getByText('Could not load that account.')).toBeInTheDocument();

	mocks.getError = undefined;
	mocks.detail = detail;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect
		.element(screen.getByRole('heading', { name: 'ada@example.org' }))
		.toBeInTheDocument();
});
