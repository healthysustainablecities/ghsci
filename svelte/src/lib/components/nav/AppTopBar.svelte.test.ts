import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The bar calls projectsQuery() → api.GET('/api/v1/projects'); goto() for "All
// projects…"; and reads page.url.pathname for the active highlight.
const { get, goto, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	goto: vi.fn(),
	pageState: { url: { pathname: '/indicators' } }
}));
vi.mock('$lib/api/client', () => ({ api: { GET: get } }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState }));

import AppTopBarHarness from './AppTopBarHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { topbar } from '$lib/stores/topbar.svelte';
import { activeRun } from '$lib/stores/activeRun.svelte';

const PROJECTS = [
	{ project_id: 'p1', codename: 'alpha', name: 'Alpha City', created_at: '2026-01-01T00:00:00Z' },
	{ project_id: 'p2', codename: 'beta', name: 'Beta City', created_at: '2026-01-02T00:00:00Z' }
];
// A computed, map-renderable indicator → the project has viewable Results.
const RENDERABLE_ITEM = {
	slug: 'pop_density',
	name: 'Population density',
	computed: true,
	value_type: 'numeric',
	result_grain: 'grid_cell'
};
// Mutable per-test seed for the indicators listing, which drives the Results gate.
let indicatorItems: Array<Record<string, unknown>> = [];

beforeEach(() => {
	get.mockReset();
	goto.mockReset();
	indicatorItems = [{ ...RENDERABLE_ITEM }];
	// URL-aware: projectsQuery hits /projects, the new Results gate hits the
	// indicators listing. Both return the openapi-fetch `{ data, error }` shape.
	get.mockImplementation((url: string) => {
		if (url === '/api/v1/projects') return Promise.resolve({ data: PROJECTS, error: undefined });
		if (url === '/api/v1/projects/{project_id}/indicators')
			return Promise.resolve({
				data: { items: indicatorItems, ingested: true },
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Alpha City', codename: 'alpha' };
	topbar.clear();
	activeRun.clear();
	activeRun.lastFinished = null;
	pageState.url.pathname = '/indicators';
});

test('renders the brand + every section link', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	for (const label of ['Explore', 'Results', 'Indicators', 'Data', 'Settings']) {
		await expect.element(screen.getByRole('link', { name: label })).toBeInTheDocument();
	}
});

test('Results is a link when the project has a renderable computed indicator', async () => {
	// Default seed includes one renderable item → Results is available.
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'Results' })).toBeInTheDocument();
});

test('Results is disabled (not a link) until indicators are ready', async () => {
	indicatorItems = []; // nothing computed → the Results section is gated
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	// The other sections stay normal links…
	await expect.element(screen.getByRole('link', { name: 'Explore' })).toBeInTheDocument();
	// …but Results renders as a disabled item with an explanatory tooltip, not a link.
	await expect.element(screen.getByTitle('Compute indicators to view results')).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Results' }).query()).toBeNull();
});

test('highlights the active section via aria-current (mocked pathname /indicators)', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Indicators' }))
		.toHaveAttribute('aria-current', 'page');
	await expect
		.element(screen.getByRole('link', { name: 'Explore' }))
		.not.toHaveAttribute('aria-current');
});

test('the project switcher opens and lists the other projects', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await expect.element(screen.getByText('Beta City')).toBeInTheDocument();
});

test('"All projects…" routes to the project manager', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await screen.getByRole('menuitem', { name: /all projects/i }).click();
	expect(goto).toHaveBeenCalledWith('/?projects');
});

test('a registered page-action snippet renders in the bar', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: /compute/i })).toBeInTheDocument();
});

test('no project open → only the brand (no section nav, no switcher)', async () => {
	projectStore.id = '';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Explore' }).query()).toBeNull();
});

test('a run in flight shows the badge on a route that does NOT own it', async () => {
	pageState.url.pathname = '/results'; // not the indicator run's owner route
	activeRun.runId = 'r1';
	activeRun.kind = 'indicator_only';
	activeRun.status = 'running';
	activeRun.counts = {
		total: 5,
		pending: 3,
		ready: 0,
		running: 0,
		succeeded: 2,
		failed: 0,
		skipped: 0,
		cancelled: 0
	};
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('run-badge')).toBeInTheDocument();
});

test('the badge is suppressed on the route that OWNS the run (no duplicate)', async () => {
	pageState.url.pathname = '/indicators'; // the indicator run's owner route
	activeRun.runId = 'r1';
	activeRun.kind = 'indicator_only';
	activeRun.status = 'running';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});

test('no run badge when idle', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});

test('clicking the run badge routes to the owning page by kind', async () => {
	// On /indicators (default), an apply is NOT owned here → the badge shows; click → Explore.
	activeRun.runId = 'r1';
	activeRun.status = 'running';
	activeRun.kind = 'apply';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByTestId('run-badge').click();
	expect(goto).toHaveBeenCalledWith('/explore');
});
