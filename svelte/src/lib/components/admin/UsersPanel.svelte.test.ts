import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

import { COLUMNS } from '$lib/admin/usersTable';
import { resetRoute, routeState } from '$lib/admin/routeMock.svelte';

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
		// Non-zero by default: the projects disclosure is DISABLED for an account
		// that owns nothing, so a zero here would silently disable the control
		// several tests below click. The disabled case has its own test in
		// `UsersPanel.layout.svelte.test.ts`.
		usage: { projects_owned: 2, workflow_runs: 0, last_run_at: null },
		...over
	};
}

const mocks = vi.hoisted(() => ({
	// Typed shape, not a bare Record: the tests reach into `page.items` to flip
	// a role or null out a usage field.
	page: {} as { items: ReturnType<typeof row>[] } & Record<string, unknown>,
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
	goto: (await import('$lib/admin/routeMock.svelte')).gotoMock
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
		POST: mocks.post
	}
}));

vi.mock('$lib/stores/auth.svelte', () => ({
	authStore: { user: { id: 'u-self' }, isAdmin: true }
}));

import UsersPanel from './UsersPanel.svelte';

beforeEach(() => {
	resetRoute();
	mocks.projects = [];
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
		truncated: false,
		next_cursor: null
	};
	mocks.patch.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.del
		.mockReset()
		.mockResolvedValue({ data: { operation_id: 'op-1', status: 'frozen' }, error: undefined });
	mocks.post.mockReset().mockResolvedValue({ data: new Blob(['x']), error: undefined });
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

/** Open a row's actions menu and return one of its items.
 *
 * The three mutations live behind a menu rather than as four side-by-side
 * buttons, so they are `role="menuitem"` and — because the menu is PORTALLED
 * out of the `overflow-x-auto` wrapper that would otherwise clip it — they are
 * not inside the row at all. Queried from the document, by accessible name. */
async function rowAction(screen: ReturnType<typeof render>, row: number, name: string) {
	const trigger = screen.container
		.querySelectorAll('tbody tr')
		[row].querySelector<HTMLElement>('[data-slot="dropdown-menu-trigger"]');
	expect(trigger, `no actions menu in row ${row}`).toBeTruthy();
	// Already open from a previous call in the same test: opening it again closes it.
	if (trigger!.getAttribute('aria-expanded') !== 'true') trigger!.click();
	return screen.getByRole('menuitem', { name });
}

test('an administrator cannot act on their own row', async () => {
	// A courtesy, not the enforcement — the server refuses self-deletion and
	// the last active administrator regardless. But offering a button that is
	// certain to 409 is just a worse error message.
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('(you)')).toBeInTheDocument();
	for (const name of ['Disable', 'Demote', 'Delete']) {
		// `aria-disabled`, not the `disabled` property: a menu item is not a form
		// control, and a disabled one stays focusable so a screen reader can still
		// reach it and hear that it is unavailable.
		const item = await rowAction(screen, 0, name);
		await expect.element(item).toHaveAttribute('aria-disabled', 'true');
	}
	// Reading your own account is not one of them: it destroys nothing.
	expect(rowButton(screen, 0, 'Details')).not.toBeDisabled();
});

test('an administrator without confirmed TOTP is flagged', async () => {
	// `require_admin` refuses an administrator who has not enrolled, so such a
	// row looks like a working administrator and is not one. The visual signal is
	// a destructive badge; the ACCESSIBLE one is the name below, and that is what
	// is asserted — an icon swap alone would leave a screen reader with "Admin".
	mocks.page.items[1].role = 'admin';
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
	await expect.element(screen.getByText('Administrator — no TOTP')).toBeInTheDocument();
	mocks.page.items[1].role = 'member';
});

test('deleting requires typing the address, and sends it as confirmation', async () => {
	// The one action with no undo. A row in a table is not something anybody
	// can sanity-check, so the address is typed and echoed to the server.
	const screen = render(UsersPanel);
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
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await (await rowAction(screen, 1, 'Disable')).click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ status: 'disabled' });
});

test('promote sends only the role it changes', async () => {
	// Its own test rather than a second click in the one above: the first call
	// reloads the list, and racing the reload only proves the test is patient.
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await (await rowAction(screen, 1, 'Promote')).click();

	expect(mocks.patch.mock.calls[0][1].body).toEqual({ role: 'admin' });
});

test('the drawer names every project the account owns', async () => {
	// The decision this panel exists for: "close this account" and "close this
	// account and its two projects" are not the same decision.
	//
	// It is answered by SHOWING them — each project by name and codename — not by
	// a sentence above the list warning about a deletion nobody has started. So
	// the assertion is on the projects themselves, which is the thing an
	// administrator actually reads before deciding.
	mocks.projects = [
		{ id: 'p-1', codename: 'las-palmas', name: 'Las Palmas' },
		{ id: 'p-2', codename: 'valencia', name: 'Valencia' }
	];
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await rowButton(screen, 1, 'Details').click();

	// Awaited through one locator, then asserted against the drawer's text:
	// `getByText` is case-insensitive, so 'valencia' matches the codename AND the
	// name 'Valencia', and every locator here would be a strict-mode violation.
	await expect.element(screen.getByText('Las Palmas')).toBeInTheDocument();
	const drawer = screen.container.querySelector('[id^="detail-"]')!;
	for (const text of ['Las Palmas', 'las-palmas', 'Valencia', 'valencia']) {
		expect(drawer.textContent, text).toContain(text);
	}
	// The drawer NAMES what deletion would take, and stops there. Transfer — the
	// non-destructive alternative — used to sit here too, and moved to the account
	// page: it is an irreversible change of ownership, and a dropdown two clicks
	// from a mis-click, inside a panel opened to read a date, is the wrong place
	// to keep it. The address in the row links straight to that page.
	expect(drawer.querySelectorAll('select')).toHaveLength(0);
});

// --- URL-backed view state -------------------------------------------
//
// These only mean anything because the route mock is reactive: `goto` writes
// the URL the component reads. With a plain object every one of them would pass
// against a component that ignored the URL completely.

test('the filter lives in the URL, so it survives a reload and a shared link', async () => {
	resetRoute('http://localhost/admin?role=admin');
	const screen = render(UsersPanel);

	await expect.element(screen.getByText('admin@example.org')).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(1);
});

test('sorting writes the URL and toggles direction on the second activation', async () => {
	const screen = render(UsersPanel);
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
	const screen = render(UsersPanel);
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
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	// Falls back to the default sort and clamps to the only page that exists.
	await expect.element(screen.getByText('Page 1 of 1')).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(2);
});

// --- table semantics --------------------------------------------------

test('the table is navigable: scoped headers, a caption and a focusable scroll region', async () => {
	const screen = render(UsersPanel);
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

test('the expand button points at the region it reveals', async () => {
	// `aria-expanded` alone tells a screen-reader user that something toggled
	// and nothing about what: the relationship is what makes it observable.
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	const button = rowButton(screen, 1, 'Details');
	const controls = button.getAttribute('aria-controls');
	expect(controls).toBeTruthy();

	await button.click();
	expect(screen.container.querySelector(`#${controls}`)).toBeTruthy();
});

// --- empty states -----------------------------------------------------

test('no matches and no accounts are different screens', async () => {
	resetRoute('http://localhost/admin?q=nobody');
	const screen = render(UsersPanel);
	await expect.element(screen.getByText(/No users match those filters/)).toBeInTheDocument();

	mocks.page = { items: [], summary: summary({ total: 0, active: 0, admins: 0 }) };
	resetRoute();
	const empty = render(UsersPanel);
	await expect.element(empty.getByText(/No accounts yet/)).toBeInTheDocument();
});

// --- alerts -----------------------------------------------------------

test('a broken administrator account is a banner, not a statistic', async () => {
	// `require_admin` refuses these on every admin route, so the count is an
	// alert: the filter it offers must isolate exactly those accounts.
	mocks.page.summary = summary({ admins_without_totp: 1 });
	const screen = render(UsersPanel);

	await expect.element(screen.getByText(/cannot use the admin surface/)).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Show them' }).click();
	expect(routeState.url.searchParams.get('totp')).toBe('missing');
	expect(routeState.url.searchParams.get('role')).toBe('admin');
});

test('a stopped deletion is surfaced, because only an administrator can resume it', async () => {
	mocks.page.summary = summary({ deletion_failed: 1 });
	const screen = render(UsersPanel);
	await expect.element(screen.getByText(/stopped and needs attention/)).toBeInTheDocument();
});

test('a response that still pages is treated as incomplete', async () => {
	// Old API, new bundle: assets outlive a deploy, so this really happens. One
	// page of accounts silently filtered and exported as if it were all of them
	// is worse than saying so.
	mocks.page = { items: [row()], next_cursor: 'more' };
	const screen = render(UsersPanel);
	await expect.element(screen.getByText('This list is incomplete')).toBeInTheDocument();
});

// --- export -----------------------------------------------------------

test('the export sends the filtered ids, in the order shown', async () => {
	resetRoute('http://localhost/admin?sort=email&order=asc');
	const screen = render(UsersPanel);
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
	const screen = render(UsersPanel);

	await expect.element(screen.getByText(/Project counts are unavailable/)).toBeInTheDocument();
	// The Projects cell is an em dash, never a 0: the count is unknown, and an
	// account reported as owning nothing is one an administrator would delete.
	const cells = [...screen.container.querySelectorAll('tbody tr td')];
	expect(cells.some((cell) => cell.textContent?.trim() === '—')).toBe(true);
	expect(cells.some((cell) => cell.textContent?.trim() === '0')).toBe(false);

	// The gate is DuckDB-only, so run activity is untouched by the degradation.
	// It lives in the drawer now, so the assertion has to open it.
	await rowButton(screen, 0, 'Details').click();
	const drawer = screen.container.querySelector('[id^="detail-"]')!;
	expect(drawer.textContent).toContain('Workflow runs');
	expect(drawer.textContent).toContain('3');
});
