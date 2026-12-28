import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

import { COLUMNS } from '#lib/admin/usersTable.js';
import { resetRoute, routeState } from '#lib/admin/routeMock.svelte.js';

function row(over: Record<string, unknown> = {}) {
	return {
		id: 'u-ada',
		email: 'ada@example.org',
		display_name: null,
		role: 'member',
		status: 'active',
		email_verified: true,
		created_at: '2026-07-02T09:00:00Z',
		last_login_at: null,
		totp_confirmed: false,
		deletion_stage: null,
		// Non-zero by default so the Projects column has something to render.
		usage: { projects_owned: 2, workflow_runs: 0, last_run_at: null },
		...over
	};
}

const mocks = vi.hoisted(() => ({
	// Typed shape, not a bare Record: the tests reach into `page.items` to flip
	// a role or null out a usage field.
	page: {} as { items: ReturnType<typeof row>[] } & Record<string, unknown>,
	usersFail: false,
	projects: [] as { id: string; codename: string; name: string }[],
	patch: vi.fn(),
	del: vi.fn(),
	post: vi.fn()
}));

function summary(over: Record<string, number> = {}) {
	return {
		total: 2,
		total_new_30d: 0,
		active: 2,
		disabled: 0,
		deleting: 0,
		deletion_failed: 0,
		admins: 1,
		admins_without_totp: 0,
		projects_owned: 0,
		projects_unattributed: 0,
		...over
	};
}

// The URL is the component's view state, so both of these must be reactive and
// must be wired to EACH OTHER — see routeMock.svelte.ts.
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
		// Path-aware: kept because the shared mock also serves the account page's
		// project list. A catch-all returning the user list would render users there.
		GET: (path: string) =>
			Promise.resolve(
				path.endsWith('/projects')
					? { data: mocks.projects, error: undefined }
					: mocks.usersFail
						? { data: undefined, error: {} }
						: { data: mocks.page, error: undefined }
			),
		PATCH: mocks.patch,
		DELETE: mocks.del,
		POST: mocks.post
	}
}));

vi.mock('#lib/stores/auth.svelte.js', () => ({
	authStore: { user: { id: 'u-self' }, isAdmin: true }
}));

import { QueryClient } from '@tanstack/svelte-query';
import ClientHarness from './ClientHarness.svelte';
import UsersPanel from './UsersPanel.svelte';

// Query-layer reads make retries a knob: OFF in tests so an error mock fails
// once, not after three background retries.
function freshClient(): QueryClient {
	return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(() => {
	resetRoute();
	mocks.projects = [];
	mocks.usersFail = false;
	mocks.page = {
		items: [
			// Newest first is the default sort, so the administrator's own row is
			// index 0 only because it is the more recent account. Distinct
			// timestamps, or the id tiebreak silently decides the row order.
			row({
				id: 'u-self',
				email: 'admin@example.org',
				role: 'admin',
				totp_confirmed: true,
				created_at: '2026-08-01T09:00:00Z'
			}),
			row()
		],
		summary: summary(),
		projects_partial: false,
		truncated: false
	};
	mocks.patch.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.del
		.mockReset()
		.mockResolvedValue({ data: { operation_id: 'op-1', status: 'frozen' }, error: undefined });
	mocks.post.mockReset().mockResolvedValue({ data: new Blob(['x']), error: undefined });
});

/** Open a row's actions menu and return one of its items.
 *
 * The three mutations live behind a menu rather than as four side-by-side
 * buttons, so they are `role="menuitem"` and — because the menu is PORTALLED
 * out of the `overflow-x-auto` wrapper that would otherwise clip it — they are
 * not inside the row at all. Queried from the document, by accessible name. */
async function rowAction(screen: Awaited<ReturnType<typeof render>>, row: number, name: string) {
	const trigger = screen.container
		.querySelectorAll('tbody tr')
		[row].querySelector<HTMLElement>('[data-slot="dropdown-menu-trigger"]');
	expect(trigger, `no actions menu in row ${row}`).toBeTruthy();
	// Already open from a previous call in the same test: opening it again closes it.
	// A pointer click, as a user opens it: a bare DOM click() leaves the menu in a
	// state where bits-ui 2.20.3+ drops the item's activation.
	if (trigger!.getAttribute('aria-expanded') !== 'true')
		await page.elementLocator(trigger!).click();
	return screen.getByRole('menuitem', { name });
}

test('an administrator cannot act on their own row', async () => {
	// A courtesy, not the enforcement — the server refuses self-deletion and
	// the last active administrator regardless. But offering a button that is
	// certain to 409 is just a worse error message.
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });

	await expect.element(screen.getByText('(you)')).toBeInTheDocument();
	for (const name of ['Disable', 'Demote', 'Delete']) {
		// `aria-disabled`, not the `disabled` property: a menu item is not a form
		// control, and a disabled one stays focusable so a screen reader can still
		// reach it and hear that it is unavailable.
		const item = await rowAction(screen, 0, name);
		await expect.element(item).toHaveAttribute('aria-disabled', 'true');
	}
	// Reading your own account is not one of them: it destroys nothing, so the
	// route to it stays open on your own row like any other.
	const own = screen.container.querySelectorAll('tbody tr')[0];
	expect(own.querySelector('a[aria-label^="Open account"]')).toBeTruthy();
});

test('an administrator without confirmed TOTP is flagged', async () => {
	// `require_admin` refuses an administrator who has not enrolled, so such a
	// row looks like a working administrator and is not one. The visual signal is
	// a destructive badge; the ACCESSIBLE one is the name below, and that is what
	// is asserted — an icon swap alone would leave a screen reader with "Admin".
	mocks.page.items[1].role = 'admin';
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });

	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
	await expect.element(screen.getByText('Administrator — no TOTP')).toBeInTheDocument();
	mocks.page.items[1].role = 'member';
});

test('deleting requires typing the address, and sends it as confirmation', async () => {
	// The one action with no undo. A row in a table is not something anybody
	// can sanity-check, so the address is typed and echoed to the server.
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	// The list loads asynchronously; wait for the row before reaching into the
	// DOM, or the row is undefined and the failure reads as a missing button.
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await (await rowAction(screen, 1, 'Delete')).click();

	await expect.element(screen.getByText(/cannot be undone/)).toBeInTheDocument();
	// The confirm stays disabled until the exact address is typed.
	const confirm = screen.getByRole('button', { name: 'Delete account' });
	await expect.element(confirm).toBeDisabled();

	// Scoped to the dialog: the toolbar's search field is a textbox too, so an
	// unscoped locator now matches two elements.
	await screen.getByRole('alertdialog').getByRole('textbox').fill('ada@example.org');
	await confirm.click();

	expect(mocks.del).toHaveBeenCalledWith('/api/v1/admin/users/{user_id}', {
		params: { path: { user_id: 'u-ada' } },
		body: { confirm_email: 'ada@example.org' }
	});
});

test('disable sends only the status it changes', async () => {
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await (await rowAction(screen, 1, 'Disable')).click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ status: 'disabled' });
});

test('promote sends only the role it changes', async () => {
	// Its own test rather than a second click in the one above: the first call
	// reloads the list, and racing the reload only proves the test is patient.
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await (await rowAction(screen, 1, 'Promote')).click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ role: 'admin' });
});

// The drawer that named an account's projects is gone; every fact it held is on
// the account page, which each row links to. NOTE: deletion is still offered from
// this table, and its confirmation says "every project it owns" without naming
// any — so nothing in this flow now shows WHICH projects a deletion destroys.

// --- URL-backed view state -------------------------------------------
//
// These only mean anything because the route mock is reactive: `goto` writes
// the URL the component reads. With a plain object every one of them would pass
// against a component that ignored the URL completely.

test('the filter lives in the URL, so it survives a reload and a shared link', async () => {
	resetRoute('http://localhost/admin?role=admin');
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });

	await expect.element(screen.getByText('admin@example.org')).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(1);
});

test('sorting writes the URL and toggles direction on the second activation', async () => {
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: /Sort by Account/ }).click();
	expect(routeState.url.searchParams.get('sort')).toBe('email');
	expect(routeState.url.searchParams.get('order')).toBe('asc');
	expect(screen.container.querySelector('th[aria-sort]')?.getAttribute('aria-sort')).toBe(
		'ascending'
	);

	await screen.getByRole('button', { name: /Sort by Account/ }).click();
	// Descending is the default, so it is ABSENT from the URL rather than spelled
	// out — a shared link should carry only what the sender actually changed. The
	// rendered direction is the assertion that matters either way.
	expect(routeState.url.searchParams.get('order')).toBeNull();
	expect(screen.container.querySelector('th[aria-sort]')?.getAttribute('aria-sort')).toBe(
		'descending'
	);
});

test('aria-sort marks exactly one column, and it is the sorted one', async () => {
	resetRoute('http://localhost/admin?sort=email&order=asc');
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	const sorted = screen.container.querySelectorAll('th[aria-sort]');
	expect(sorted).toHaveLength(1);
	expect(sorted[0].getAttribute('aria-sort')).toBe('ascending');
	expect(sorted[0].textContent).toContain('Account');
});

test('a junk sort or page in the URL is rejected, not obeyed', async () => {
	// A query string is exactly as untrusted as a form, even though it never
	// reaches SQL: `sort` selects a comparator and `page` slices an array.
	resetRoute('http://localhost/admin?sort=DROP+TABLE&page=99&per=99999');
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	// Falls back to the default sort and clamps to the only page that exists.
	await expect.element(screen.getByText('Page 1 of 1')).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(2);
});

// --- table semantics --------------------------------------------------

test('the table is navigable: scoped headers, a caption and a focusable scroll region', async () => {
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	// Every header scoped: without `scope` a screen reader gives no column
	// context per cell, and this table is too wide to guess. Counted against
	// COLUMNS rather than a literal, so adding one cannot silently skip it.
	const headers = screen.container.querySelectorAll('thead th');
	expect(headers).toHaveLength(COLUMNS.length);
	for (const header of headers) expect(header.getAttribute('scope')).toBe('col');

	// The identifying cell is a row header, so each row announces its account.
	expect(screen.container.querySelector('tbody th')?.getAttribute('scope')).toBe('row');
	expect(screen.container.querySelector('caption')).toBeTruthy();

	// A scroll container with no focusable child is a keyboard trap.
	const region = screen.container.querySelector('[role="region"]');
	expect(region?.getAttribute('tabindex')).toBe('0');
	expect(region?.getAttribute('aria-label')).toBeTruthy();
});

test('the route to an account is named, not just an arrow', async () => {
	// There is one icon-only control per row and no text beside it, so its
	// accessible name is the whole of what a screen-reader user gets. "Open
	// account" alone would be ambiguous in a list of accounts — it carries the
	// address, which is the only thing that distinguishes one row from the next.
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	const link = screen.container
		.querySelectorAll('tbody tr')[1]
		.querySelector('a[aria-label^="Open account"]')!;
	expect(link.getAttribute('aria-label')).toContain('ada@example.org');
	expect(link.getAttribute('href')).toContain('/admin/users/');
});

// --- empty states -----------------------------------------------------

test('no matches and no accounts are different screens', async () => {
	resetRoute('http://localhost/admin?q=nobody');
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText(/No users match those filters/)).toBeInTheDocument();

	mocks.page = { items: [], summary: summary({ total: 0, active: 0, admins: 0 }) };
	resetRoute();
	const empty = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(empty.getByText(/No accounts yet/)).toBeInTheDocument();
});

// --- alerts -----------------------------------------------------------

test('a broken administrator account is a banner, not a statistic', async () => {
	// `require_admin` refuses these on every admin route, so the count is an
	// alert: the filter it offers must isolate exactly those accounts.
	mocks.page.summary = summary({ admins_without_totp: 1 });
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });

	await expect.element(screen.getByText(/cannot use the admin surface/)).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Show them' }).click();
	expect(routeState.url.searchParams.get('totp')).toBe('missing');
	expect(routeState.url.searchParams.get('role')).toBe('admin');
});

test('a stopped deletion is surfaced, because only an administrator can resume it', async () => {
	mocks.page.summary = summary({ deletion_failed: 1 });
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText(/stopped and needs attention/)).toBeInTheDocument();
});

test('a response without the summary is treated as incomplete', async () => {
	mocks.page = { items: [row()], projects_partial: false, truncated: false };
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('This list is incomplete')).toBeInTheDocument();
});

// --- export -----------------------------------------------------------

test('the export sends the filtered ids, in the order shown', async () => {
	resetRoute('http://localhost/admin?sort=email&order=asc');
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: /Export 2 users/ }).click();

	expect(mocks.post.mock.calls[0][0]).toBe('/api/v1/admin/users/export');
	expect(mocks.post.mock.calls[0][1].body).toEqual({ user_ids: ['u-ada', 'u-self'] });
});

test('degraded project counts render as unknown, not as zero', async () => {
	mocks.page.items = [
		row({ usage: { projects_owned: null, workflow_runs: 3, last_run_at: null } })
	];
	mocks.page.projects_partial = true;
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });

	await expect.element(screen.getByText(/Project counts are unavailable/)).toBeInTheDocument();
	// The Projects cell is an em dash, never a 0: the count is unknown, and an
	// account reported as owning nothing is one an administrator would delete.
	const cells = [...screen.container.querySelectorAll('tbody tr td')];
	expect(cells.some((cell) => cell.textContent?.trim() === '—')).toBe(true);
	expect(cells.some((cell) => cell.textContent?.trim() === '0')).toBe(false);

	// The gate is DuckDB-only, so run activity is untouched by the degradation —
	// but the table does not carry it. It is on the account page, which the row
	// links to; `UserDetail.svelte.test.ts` covers that it renders there.
});

test('a list that could not be read is not called empty', async () => {
	mocks.usersFail = true;
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await expect.element(screen.getByText('Could not load users.')).toBeInTheDocument();
	expect(screen.getByText(/No accounts yet/).elements()).toHaveLength(0);

	mocks.usersFail = false;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
});

test('the role filter is written to the URL', async () => {
	const screen = await render(ClientHarness, { client: freshClient(), component: UsersPanel });
	await screen.getByRole('radio', { name: 'Administrators' }).click();
	expect(routeState.url.searchParams.get('role')).toBe('admin');
});
