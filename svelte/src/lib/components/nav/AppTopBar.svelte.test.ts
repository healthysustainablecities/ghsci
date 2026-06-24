import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The bar calls projectsQuery() → api.GET('/api/v1/projects'); goto() for project
// management actions; and reads page.url.pathname for the active highlight.
const { get, put, goto, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	put: vi.fn(),
	goto: vi.fn(),
	pageState: { url: { pathname: '/indicators' } }
}));
vi.mock('$lib/api/client', () => ({ api: { GET: get, PUT: put } }));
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
// The shared staleness verdict — Results is gated on current AND renderable.
let resultsStatus = 'current';

beforeEach(() => {
	get.mockReset();
	put.mockReset();
	goto.mockReset();
	put.mockResolvedValue({ error: undefined, response: { status: 200 } });
	indicatorItems = [{ ...RENDERABLE_ITEM }];
	resultsStatus = 'current';
	// URL-aware: projectsQuery hits /projects; the Results gate reads BOTH the
	// indicators listing (renderable?) and analysis-state (current?). All return the
	// openapi-fetch `{ data, error }` shape.
	get.mockImplementation((url: string) => {
		if (url === '/api/v1/projects') return Promise.resolve({ data: PROJECTS, error: undefined });
		if (url === '/api/v1/projects/{project_id}/indicators')
			return Promise.resolve({
				data: { items: indicatorItems, ingested: true },
				error: undefined
			});
		if (url === '/api/v1/projects/{project_id}/analysis/state')
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: { status: 'current', run_id: null, reason_codes: [] },
					indicators: { status: resultsStatus, run_id: null, reason_codes: [] },
					results: { status: resultsStatus, run_id: null, reason_codes: [] },
					overall_status: resultsStatus,
					reasons: [],
					active_run_id: null
				},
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
	for (const label of ['Explore', 'Indicators', 'Results', 'Data', 'Settings']) {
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

test('Results is disabled when results are stale, even with a computed item cached', async () => {
	// Settings changed → the verdict is stale → Results is unavailable (treated as
	// absent) despite the cached computed indicator.
	resultsStatus = 'stale';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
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
	await expect.element(screen.getByText(/^beta$/i)).not.toBeInTheDocument();
});

test('project menu exposes explicit switch and create actions', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /switch project/i }))
		.toBeInTheDocument();
	await expect.element(screen.getByRole('menuitem', { name: /new project/i })).toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /switch project/i }).click();
	expect(goto).toHaveBeenCalledWith('/?projects');
});

test('"New project…" routes to project creation', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await screen.getByRole('menuitem', { name: /new project/i }).click();
	expect(goto).toHaveBeenCalledWith('/?new-project');
});

test('"Close project" clears the open project and returns to the selector', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /alpha city/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /close project/i }))
		.toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /close project/i }).click();
	// close() drops the open project (+ its resume pointer); the home route then
	// shows the selector because projectStore.id is empty.
	expect(projectStore.id).toBe('');
	expect(goto).toHaveBeenCalledWith('/');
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
	// /results does NOT own an apply run → the badge shows; click → Explore.
	pageState.url.pathname = '/results';
	activeRun.runId = 'r1';
	activeRun.status = 'running';
	activeRun.kind = 'apply';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByTestId('run-badge').click();
	expect(goto).toHaveBeenCalledWith('/explore');
});

test('an apply run on /indicators is owned there (no duplicate badge)', async () => {
	// Regression: /indicators chains apply→indicators and shows the apply phase
	// inline, so the global badge must stay hidden (else two "Building map data" pills).
	pageState.url.pathname = '/indicators';
	activeRun.runId = 'r1';
	activeRun.kind = 'apply';
	activeRun.status = 'running';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});
