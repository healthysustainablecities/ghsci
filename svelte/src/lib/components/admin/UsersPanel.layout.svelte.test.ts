// Layout regression guard for the users table.
//
// Separate from `UsersPanel.svelte.test.ts` because it is the one test that
// needs REAL styles: it imports `app.css` so Tailwind's utilities and the
// responsive breakpoints actually apply. Every other component test runs
// unstyled, where `hidden md:table-cell`, `truncate` and `whitespace-nowrap`
// are inert — which is why none of them could catch what this catches.
//
// What it catches: the table shipped with four text buttons per row
// ("Projects | Disable | Promote | Delete"), ~340px of the row's width. That
// squeezed every other column until its content wrapped, and a ten-column
// table rendered three text lines deep per row — unreadable at any width.
import '../../../app.css';
import { page as browser } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { afterAll, beforeEach, expect, test, vi } from 'vitest';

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
		last_login_at: '2026-08-09T14:32:00Z',
		totp_confirmed: false,
		deletion_stage: null,
		usage: {
			projects_owned: 3,
			workflow_runs: 12,
			last_run_at: '2026-08-10T11:02:00Z',
			storage_bytes: 4_512_000_000,
			storage_measured_at: '2026-08-09T14:32:00Z'
		},
		...over
	};
}

const mocks = vi.hoisted(() => ({
	page: {} as Record<string, unknown>,
	fn: vi.fn()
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
					: { data: mocks.page, error: undefined }
			),
		PATCH: mocks.fn,
		DELETE: mocks.fn,
		POST: mocks.fn
	}
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({
	authStore: { user: { id: 'u-self' }, isAdmin: true }
}));

import { QueryClient } from '@tanstack/svelte-query';
import UsersPanelHarness from './UsersPanelHarness.svelte';

// Query-layer reads make retries a knob: OFF in tests so an error mock fails
// once, not after three background retries.
function freshClient(): QueryClient {
	return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

// One browser context serves every test file, so the viewport this file
// resizes stays resized for whatever runs next. Put it back.
const DEFAULT_VIEWPORT = [window.innerWidth, window.innerHeight] as const;
afterAll(async () => {
	await browser.viewport(DEFAULT_VIEWPORT[0], DEFAULT_VIEWPORT[1]);
});

beforeEach(() => {
	resetRoute();
	mocks.page = {
		items: [
			// Deliberately the worst realistic content: a long institutional address,
			// an unenrolled administrator, and every status the table can render.
			row({ id: 'u-b', email: 'a-very-long-address@some-institution.example.org' }),
			row({ id: 'u-c', email: 'carl@example.org', role: 'admin', totp_confirmed: false }),
			row({ id: 'u-d', email: 'dee@example.org', status: 'disabled' }),
			row({ id: 'u-e', email: 'eve@example.org', deletion_stage: 'in_progress' }),
			row({ id: 'u-f', email: 'fay@example.org', deletion_stage: 'failed' })
		],
		summary: {
			total: 5,
			total_new_30d: 2,
			active: 3,
			disabled: 1,
			deleting: 1,
			deletion_failed: 1,
			admins: 1,
			admins_without_totp: 1,
			projects_owned: 15,
			projects_unattributed: 3,
			storage_bytes: 27_000_000_000,
			storage_measured_at: '2026-08-09T14:32:00Z'
		},
		projects_partial: false,
		truncated: false,
		next_cursor: null
	};
	mocks.fn.mockReset().mockResolvedValue({ data: {}, error: undefined });
});

/** One line of body text, measured from the document rather than hard-coded, so
 *  this does not fail on a font or a `text-sm` change that is not a regression. */
function lineHeight(container: HTMLElement): number {
	const probe = document.createElement('span');
	probe.className = 'text-sm';
	probe.textContent = 'x';
	container.appendChild(probe);
	const height = probe.getBoundingClientRect().height;
	probe.remove();
	return height;
}

/** How many text lines a cell is ALLOWED, times the line height.
 *
 *  A timestamp cell stacks its date over its time on purpose — the column is
 *  then as narrow as the date, and the second line is free because the account
 *  cell already makes every row two lines tall. That is a deliberate two, not a
 *  wrap, so it is measured against two. Everything else gets one, plus enough
 *  slack for a badge's border and padding. */
function allowance(cell: Element, line: number): number {
	return cell.querySelector('.flex-col') ? line * 2.6 : line * 1.6;
}

/** The height of a cell's CONTENT, not of the cell.
 *
 *  Every `<td>` in a row stretches to the row's height, so measuring the cell
 *  tells you only how tall the tallest cell is. A Range over the cell's
 *  contents measures the text and inline boxes themselves, which is what
 *  "did this wrap?" actually asks. */
function contentHeight(cell: Element): number {
	const range = document.createRange();
	range.selectNodeContents(cell);
	return range.getBoundingClientRect().height;
}

/** The cells whose content is TEXT, and must therefore never wrap.
 *
 *  Three exclusions. The account cell is a `<th>` and is allowed two lines by
 *  design — the address, and the display name under it. The first and last
 *  `<td>` hold the disclosure and the actions menu: both are sized by their
 *  28px control rather than by a line of text, so a text-line bound says
 *  nothing about them, and their widths are asserted separately below. */
function wrappableCells(tr: Element): Element[] {
	return [...tr.querySelectorAll('td')]
		.slice(1, -1)
		.filter((cell) => getComputedStyle(cell).display !== 'none');
}

test('every row is one line tall, and the table fits without scrolling', async () => {
	await browser.viewport(1440, 900);
	const screen = await render(UsersPanelHarness, { props: { client: freshClient() } });
	await expect.element(screen.getByText('carl@example.org')).toBeInTheDocument();

	const line = lineHeight(screen.container);
	const rows = [...screen.container.querySelectorAll('tbody tr')];
	expect(rows).toHaveLength(5);

	for (const tr of rows) {
		for (const cell of wrappableCells(tr)) {
			// A badge is taller than bare text (border plus its own padding), so the
			// bar sits above one line; a WRAPPED cell costs a whole extra line and
			// lands far outside it.
			expect(contentHeight(cell), cell.textContent?.trim()).toBeLessThan(allowance(cell, line));
		}
	}

	// All seven columns are visible at this width and the wrapper does not scroll:
	// nothing is pushed out of reach, and nothing had to wrap to fit.
	const wrapper = screen.container.querySelector('table')!.parentElement!;
	expect(wrapper.scrollWidth).toBeLessThanOrEqual(wrapper.clientWidth);
	const visibleHeaders = [...screen.container.querySelectorAll('thead th')].filter(
		(th) => getComputedStyle(th).display !== 'none'
	);
	expect(visibleHeaders).toHaveLength(7);
});

test('a row carries its controls in one cell at the end, not four in a block', async () => {
	// The specific regression: every button added back to the row costs every
	// other column its width, and the numeric columns are the first to wrap. The
	// leading disclosure is gone with the drawer it opened, so both controls —
	// the link to the account and the actions menu — sit together at the end.
	await browser.viewport(1440, 900);
	const screen = await render(UsersPanelHarness, { props: { client: freshClient() } });
	await expect.element(screen.getByText('carl@example.org')).toBeInTheDocument();

	const cells = [...screen.container.querySelectorAll('tbody tr')[0].querySelectorAll('td')];
	const actions = cells.at(-1)!;
	expect(actions.querySelectorAll('a')).toHaveLength(1);
	expect(actions.querySelectorAll('button')).toHaveLength(1);
	// `w-px`: the column takes the width of its controls, not a share of the table's.
	expect(actions.getBoundingClientRect().width).toBeLessThan(120);
});

test('every row offers a way to the account it names', async () => {
	// The drawer used to answer "tell me more about this account" in place. It was
	// a smaller copy of the account page, so it went — which makes the route to
	// that page the thing this table must not lose. It is stated twice: the
	// address itself, and a control at the end of the row.
	const screen = await render(UsersPanelHarness, { props: { client: freshClient() } });
	await expect.element(screen.getByText('carl@example.org')).toBeInTheDocument();

	for (const [i, tr] of [...screen.container.querySelectorAll('tbody tr')].entries()) {
		const links = [...tr.querySelectorAll('a')].map((a) => a.getAttribute('href'));
		expect(
			links.filter((href) => href?.startsWith('/admin/users/')),
			`row ${i}`
		).toHaveLength(2);
	}
});

test('the panel drops columns to fit itself, and never scrolls sideways', async () => {
	// The bug this pins: column visibility used to be VIEWPORT breakpoints
	// (`hidden lg:table-cell`) while the panel sat in a narrower column. On a
	// wide display the viewport said "show all eleven" and the table then
	// scrolled sideways inside a box that could not fit them. The thresholds are
	// container queries now, so they are asked about the width that decides.
	const screen = await render(UsersPanelHarness, { props: { client: freshClient() } });
	await expect.element(screen.getByText('carl@example.org')).toBeInTheDocument();
	const line = lineHeight(screen.container);

	// 600 is the floor: below it the four columns that never hide — account, role,
	// status and actions — cannot shrink further, and the focusable scroll wrapper
	// is the correct answer on a phone.
	const widths = [600, 700, 860, 1080, 1104, 1440];
	let previous = 0;

	for (const width of widths) {
		await browser.viewport(width, 900);
		await new Promise((resolve) => setTimeout(resolve, 60));

		const wrapper = screen.container.querySelector('table')!.parentElement!;
		expect(wrapper.scrollWidth, `sideways scroll at ${width}px`).toBeLessThanOrEqual(
			wrapper.clientWidth
		);

		const shown = [...screen.container.querySelectorAll('thead th')].filter(
			(th) => getComputedStyle(th).display !== 'none'
		).length;
		// Monotonic: a wider panel never shows FEWER columns.
		expect(shown, `at ${width}px`).toBeGreaterThanOrEqual(previous);
		previous = shown;

		for (const tr of screen.container.querySelectorAll('tbody tr')) {
			for (const cell of wrappableCells(tr)) {
				expect(contentHeight(cell), `at ${width}px: ${cell.textContent?.trim()}`).toBeLessThan(
					allowance(cell, line)
				);
			}
		}
	}

	// The widest step actually reached the full set, so the sweep proved
	// something rather than passing on a table that never grew.
	expect(previous).toBe(7);
});
