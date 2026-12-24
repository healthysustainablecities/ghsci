import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import { page } from 'vitest/browser';

// The bar calls projectsQuery() → api.GET('/api/v1/projects'); goto() for project
// management actions; and reads page.url.pathname for the active highlight.
const { get, put, post, goto, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	put: vi.fn(),
	post: vi.fn(),
	goto: vi.fn(),
	pageState: { url: { pathname: '/projects/p1/analysis' } }
}));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get, PUT: put, POST: post } }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState, navigating: { to: null } }));

import { queryKeys } from '#lib/api/queryKeys.js';
import AppTopBarHarness from './AppTopBarHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';

let workflowResponse: unknown = null;
let analysisResponse: unknown;
const component = (status: string) => ({ status, affected: [] });
const STALE_ANALYSIS = {
	map_layers: component('current'),
	indicators: component('stale'),
	reports: component('unavailable'),
	results: { ...component('stale'), reason_codes: [] },
	overall_status: 'stale',
	reasons: [],
	active_run_id: null
};
const CURRENT_ANALYSIS = {
	...STALE_ANALYSIS,
	indicators: component('current'),
	reports: component('current'),
	results: { ...component('current'), reason_codes: [] },
	overall_status: 'current'
};
const RUNNING_WORKFLOW = {
	workflow_run_id: 'wf1',
	status: 'running',
	scope: 'required',
	target_phase: 'indicator_computation',
	error: null,
	phases: [
		{
			id: 'ph1',
			phase_key: 'indicator_computation',
			position: 100,
			status: 'running',
			steps_total: 10,
			steps_done: 3,
			warning_count: 0,
			error: null,
			freshness: 'missing',
			tasks: []
		}
	]
};

const PROJECTS = [
	{ project_id: 'p1', codename: 'alpha', name: 'Alpha City', created_at: '2026-01-01T00:00:00Z' },
	{ project_id: 'p2', codename: 'beta', name: 'Beta City', created_at: '2026-01-02T00:00:00Z' }
];
beforeEach(() => {
	get.mockReset();
	put.mockReset();
	post.mockReset();
	goto.mockReset();
	put.mockResolvedValue({ error: undefined, response: { status: 200 } });
	workflowResponse = null;
	analysisResponse = CURRENT_ANALYSIS;
	get.mockImplementation((url: string) => {
		if (url === '/api/v1/projects/{project_id}/analysis/state')
			return Promise.resolve({ data: analysisResponse, error: undefined });
		if (url === '/api/v1/projects/{project_id}/workflow-state')
			return workflowResponse === Symbol.for('offline')
				? Promise.reject(new TypeError('Failed to fetch'))
				: Promise.resolve({ data: workflowResponse, error: undefined });
		if (url === '/api/v1/projects') return Promise.resolve({ data: PROJECTS, error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
	projectStore.id = 'p1';
	// Readiness-complete, so the chip states the run rather than the setup.
	projectStore.config = {
		...projectStore.config,
		name: 'Alpha City',
		codename: 'alpha',
		country: { code: 'IT' },
		region: {
			kind: 'place',
			query: 'Turin, Italy',
			country_code: 'IT',
			osm_type: 'relation',
			osm_id: 44880
		}
	};
	workflowActivity.state = null;
	pageState.url.pathname = '/projects/p1/analysis';
});

test('project settings links to the settings workspace and highlights every settings route', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('utility-actions').getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('href', '/projects/p1/settings/general');
	await expect
		.element(screen.getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('aria-current', 'page');
});

test('marks the global preferences destination current on every Preferences page', async () => {
	pageState.url.pathname = '/preferences/language';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Preferences' }))
		.toHaveAttribute('aria-current', 'page');
});

test('the project name is a link to that project’s Overview', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	// The Overview needs a labelled address in the chrome. The brand cannot be it:
	// it points at `/`, which resolves through the resume pointer — the last project
	// opened in ANY tab, not the one this address names.
	await expect
		.element(screen.getByRole('link', { name: 'Alpha City' }))
		.toHaveAttribute('href', '/projects/p1');
	expect(screen.getByRole('link', { name: 'Alpha City' }).query()).not.toHaveAttribute(
		'aria-current'
	);
});

test('the project name is marked current on the Overview itself', async () => {
	pageState.url.pathname = '/projects/p1';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Alpha City' }))
		.toHaveAttribute('aria-current', 'page');
});

test('the project switcher opens and lists the other projects', async () => {
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect.element(screen.getByText('Beta City')).toBeInTheDocument();
	await expect.element(screen.getByText(/^beta$/i)).not.toBeInTheDocument();
});

test('switching project navigates to the same section under the new project', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /beta city/i }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p2/settings/network');
	// The address IS the switch. Opening the project here instead raced the project
	// layout's URL→store effect, which saw the address still naming the old project
	// and re-opened it — the switch silently undid itself.
	expect(projectStore.id).toBe('p1');
});

test('switching from the Overview stays on the Overview', async () => {
	pageState.url.pathname = '/projects/p1';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /beta city/i }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p2');
});

test('selecting the project already in the address is a no-op', async () => {
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /alpha city/i }).click();
	expect(goto).not.toHaveBeenCalled();
});

test('project menu offers ONE route to the picker, not one per tab', async () => {
	// "Switch project…" and "New project…" were two labels for the same
	// destination once the picker stopped having a tab each.
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /new project/i }))
		.not.toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /all projects/i }).click();
	expect(goto).toHaveBeenCalledWith('/?projects');
});

test('"Close project" clears the open project and returns to the selector', async () => {
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /close project/i }))
		.toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /close project/i }).click();
	// close() drops the open project (+ its resume pointer); the home route then
	// shows the selector because projectStore.id is empty.
	expect(projectStore.id).toBe('');
	expect(goto).toHaveBeenCalledWith('/');
});

test('no project open → the brand and Preferences, but no section nav', async () => {
	projectStore.id = '';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Explore' }).query()).toBeNull();
	// Preferences are app/device settings (theme, map display), so the link must
	// survive with no project open — the project-scoped Settings link must not.
	await expect.element(screen.getByRole('link', { name: 'Preferences' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Settings' }).query()).toBeNull();
});

const chip = (screen: Awaited<ReturnType<typeof render>>) =>
	screen.getByRole('button', { name: /Show run status$/ });

test('on Data a running workflow shows the chip with its headline and Cancel', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	await expect.element(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
});

test('on Settings with no run the chip shows the rest state', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/settings/general';
	analysisResponse = STALE_ANALYSIS;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Needs an update/);
	await expect.element(screen.getByRole('button', { name: 'Update analysis' })).toBeInTheDocument();
});

test('the Overview states the run itself: no chip there', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'Alpha City' })).toBeInTheDocument();
	expect(chip(screen).query()).toBeNull();
});

test('away from Analysis the chip’s action and its Log lead to the Analysis page', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	analysisResponse = STALE_ANALYSIS;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: 'Update analysis' }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis?autorun=1');
	await chip(screen).click();
	await screen.getByRole('button', { name: 'Log' }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis?panel=workflow');
});

test('only the report out of date: the chip names it and leads to updating it alone', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	analysisResponse = { ...CURRENT_ANALYSIS, reports: component('stale') };
	const [phase] = RUNNING_WORKFLOW.phases;
	workflowResponse = {
		...RUNNING_WORKFLOW,
		status: 'succeeded',
		phases: [
			{ ...phase, status: 'succeeded', freshness: 'current' },
			{ ...phase, phase_key: 'report_generation', status: 'succeeded', freshness: 'stale' }
		]
	};
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Report out of date/);
	await screen.getByRole('button', { name: 'Update report' }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis?autorun=report');
});

test('Cancel on the chip cancels the run from any page', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	post.mockResolvedValue({ data: {}, error: undefined });
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: 'Cancel' }).click();
	await expect
		.poll(() => post.mock.calls[0]?.[0])
		.toBe('/api/v1/workflow-runs/{workflow_run_id}/cancel');
});

test('a run that ends while on Data flips the chip to rest with no remount', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient();
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	const node = chip(screen).element();
	workflowResponse = {
		...RUNNING_WORKFLOW,
		status: 'succeeded',
		phases: RUNNING_WORKFLOW.phases.map((phase) => ({
			...phase,
			status: 'succeeded',
			steps_done: 10,
			freshness: 'current',
			completed_at: '2026-12-18T10:15:00Z'
		}))
	};
	await client.invalidateQueries();
	await expect.element(chip(screen)).toMatchTextContent(/Results ready/);
	expect(chip(screen).element()).toBe(node);
	expect(screen.getByRole('button', { name: 'Cancel' }).query()).toBeNull();
});

test('a run that ends on another page marks the project’s workspace as out of date', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient();
	const workspace = queryKeys.projectWorkspace('p1');
	client.setQueryData(workspace, {});
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	expect(client.getQueryState(workspace)?.isInvalidated).toBe(false);
	workflowResponse = { ...RUNNING_WORKFLOW, status: 'succeeded' };
	await client.invalidateQueries({ queryKey: queryKeys.projectWorkflowState('p1') });
	await expect.poll(() => client.getQueryState(workspace)?.isInvalidated).toBe(true);
});

test('a phase that ends has the workspace and the analysis state read again', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient();
	const workspace = queryKeys.projectWorkspace('p1');
	client.setQueryData(workspace, {});
	const areas = queryKeys.areaSummary('p1', 'rs-area');
	const region = queryKeys.layerGeojson('p1', 'region', 'h1');
	client.setQueryData(areas, {});
	client.setQueryData(region, {});
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	const stateReads = () =>
		get.mock.calls.filter(([path]) => String(path).endsWith('/analysis/state')).length;
	const before = stateReads();
	const [indicators] = RUNNING_WORKFLOW.phases;
	workflowResponse = {
		...RUNNING_WORKFLOW,
		phases: [
			{ ...indicators, status: 'succeeded' },
			{ ...indicators, id: 'ph2', phase_key: 'report_generation', position: 200 }
		]
	};
	await client.invalidateQueries({ queryKey: queryKeys.projectWorkflowState('p1') });
	await expect.poll(() => client.getQueryState(workspace)?.isInvalidated).toBe(true);
	await expect.poll(stateReads, { timeout: 1000 }).toBeGreaterThan(before);
	expect(client.getQueryState(areas)?.isInvalidated).toBe(true);
	expect(client.getQueryState(region)?.isInvalidated).toBe(true);
});

test('a run that starts while on Data flips the chip to running with no remount', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	const client = new QueryClient();
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Results ready/);
	const node = chip(screen).element();
	workflowResponse = RUNNING_WORKFLOW;
	await client.invalidateQueries();
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	expect(chip(screen).element()).toBe(node);
	await expect.element(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
});

test('offline mid-run the chip says Reconnecting and offers nothing', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	workflowResponse = Symbol.for('offline');
	await client.invalidateQueries();
	await expect.element(chip(screen)).toMatchTextContent(/Reconnecting…/);
	expect(screen.getByRole('button', { name: 'Cancel' }).query()).toBeNull();
	workflowResponse = RUNNING_WORKFLOW;
	await client.invalidateQueries();
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
});

test('on a phone the chip is a dot that opens the summary sheet; on Analysis the map carries it', async () => {
	await page.viewport(414, 896);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await chip(screen).click();
	await expect.element(screen.getByRole('dialog')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('dialog').getByRole('button', { name: 'Cancel' }))
		.toBeInTheDocument();
});

// One live region for the run on every page: on Analysis the top bar's chip on
// a wide screen, the map's pill on a phone.
test('on Analysis the top bar carries the chip on a wide screen', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/analysis';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	expect(
		screen.container.querySelectorAll('[role="status"]:not([aria-hidden="true"])')
	).toHaveLength(1);
});

test('on Analysis on a phone the top bar shows no chip: the map pill has it', async () => {
	await page.viewport(414, 896);
	pageState.url.pathname = '/projects/p1/analysis';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'Alpha City' })).toBeInTheDocument();
	expect(chip(screen).query()).toBeNull();
	expect(
		screen.container.querySelectorAll('[role="status"]:not([aria-hidden="true"])')
	).toHaveLength(0);
});
