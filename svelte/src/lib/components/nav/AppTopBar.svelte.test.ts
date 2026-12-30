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
	pageState: { url: new URL('http://localhost/projects/p1/analysis'), route: { id: null } }
}));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get, PUT: put, POST: post } }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState, navigating: { to: null } }));

import { queryKeys } from '#lib/api/queryKeys.js';
import AppTopBarHarness from './AppTopBarHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';

let workflowResponse: unknown = null;
let analysisResponse: unknown;
const component = (status: string) => ({ status, affected: [] });
const STALE_ANALYSIS = {
	has_data: true,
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

const WORKSPACE = {
	actions: ['update_workflow', 'cancel_workflow'],
	map_indicators: { items: [] },
	city_indicators: { items: [] },
	area_indicators: { items: [] }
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
		if (url === '/api/v1/projects/{project_id}/workspace')
			return Promise.resolve({ data: WORKSPACE, error: undefined });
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
	currentRun.panelOpen = false;
	pageState.url.pathname = '/projects/p1/analysis';
});

test('project settings links to the settings workspace and highlights every settings route', async () => {
	pageState.url.pathname = '/projects/p1/settings/pipeline';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('utility-actions').getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('href', '/projects/p1/settings/project');
	await expect
		.element(screen.getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('aria-current', 'page');
	await expect.element(screen.getByRole('link', { name: 'Settings' })).toHaveClass('bg-accent');
	await expect
		.element(screen.getByRole('link', { name: 'Settings' }))
		.not.toHaveClass('bg-primary');
});

test('marks the global preferences destination current on every Preferences page', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/preferences/language';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Preferences' }))
		.toHaveAttribute('aria-current', 'page');
	await expect.element(screen.getByRole('link', { name: 'Preferences' })).toHaveClass('bg-accent');
	// Off a settings route the gear has no tint.
	await expect.element(screen.getByRole('link', { name: 'Settings' })).not.toHaveClass('bg-accent');
});

test('the project’s pages are always in the bar, and the current one is marked', async () => {
	for (const [width, path, current] of [
		[1280, '/projects/p1', 'Overview'],
		[1280, '/projects/p1/settings/pipeline', null],
		[390, '/projects/p1/data', 'Data']
	] as const) {
		await page.viewport(width, 844);
		pageState.url.pathname = path;
		const screen = await render(AppTopBarHarness, { client: new QueryClient() });
		const links = screen.getByRole('navigation', { name: 'Project pages' }).getByRole('link');
		await expect.element(links.nth(2)).toBeVisible();
		expect(
			links.elements().map((link) => [link.textContent?.trim(), link.getAttribute('href')])
		).toEqual([
			['Overview', '/projects/p1'],
			['Analysis', '/projects/p1/analysis'],
			['Data', '/projects/p1/data']
		]);
		expect(
			links
				.elements()
				.filter((link) => link.getAttribute('aria-current') === 'page')
				.map((link) => link.textContent?.trim())
		).toEqual(current ? [current] : []);
		await screen.unmount();
	}
	await page.viewport(1280, 844);
});

test('a project without data has no link to Data, and the link holds its place until that is known', async () => {
	let answer: (value: unknown) => void = () => {};
	const listed = get.getMockImplementation()!;
	get.mockImplementation((url: string) =>
		url.endsWith('/analysis/state') ? new Promise((resolve) => (answer = resolve)) : listed(url)
	);
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	const names = () =>
		[...screen.getByRole('navigation', { name: 'Project pages' }).element().children].map(
			(link) => [link.textContent?.trim(), link.classList.contains('invisible')]
		);
	const [overview, analysis] = [
		['Overview', false],
		['Analysis', false]
	];
	expect(names()).toEqual([overview, analysis, ['Data', true]]);
	answer({ data: { ...CURRENT_ANALYSIS, has_data: false }, error: undefined });
	await expect.poll(names).toEqual([overview, analysis]);
});

test('a read that fails takes no link away', async () => {
	const listed = get.getMockImplementation()!;
	get.mockImplementation((url: string) =>
		url.endsWith('/analysis/state') ? Promise.reject(new TypeError('down')) : listed(url)
	);
	const screen = await render(AppTopBarHarness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});
	await expect.element(screen.getByRole('link', { name: 'Data' })).toBeVisible();
});

test('the project switcher opens and lists the other projects', async () => {
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect.element(screen.getByText('Beta City')).toBeInTheDocument();
	await expect.element(screen.getByText(/^beta$/i)).not.toBeInTheDocument();
});

test('switching project navigates to the same section under the new project', async () => {
	pageState.url.pathname = '/projects/p1/settings/pipeline';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /beta city/i }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p2/settings/pipeline');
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

test('a phone has one More menu for Preferences and Help', async () => {
	await page.viewport(375, 812);
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByRole('link', { name: 'Preferences' }).query()).toBeNull();
	expect(screen.getByRole('button', { name: 'Help', exact: true }).query()).toBeNull();
	await screen.getByRole('button', { name: 'More', exact: true }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: 'Preferences' }))
		.toHaveAttribute('href', '/preferences');
	await expect.element(screen.getByRole('menuitem', { name: 'Report a problem' })).toBeVisible();
});

test('no project open → the brand and Preferences, but no section nav', async () => {
	await page.viewport(1280, 800);
	projectStore.id = '';
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	expect(screen.getByRole('navigation').query()).toBeNull();
	// Preferences are app/device settings (theme, map display), so the link must
	// survive with no project open — the project-scoped Settings link must not.
	await expect.element(screen.getByRole('link', { name: 'Preferences' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Settings' }).query()).toBeNull();
});

const reads = (path: string) => get.mock.calls.filter(([url]) => String(url).endsWith(path)).length;
const chip = (screen: Awaited<ReturnType<typeof render>>) =>
	screen.getByRole('button', { name: /Details$/ });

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
	pageState.url.pathname = '/projects/p1/settings/project';
	analysisResponse = STALE_ANALYSIS;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Needs an update/);
	await expect.element(screen.getByRole('button', { name: 'Update analysis' })).toBeInTheDocument();
});

test('on the Overview a running workflow offers Cancel too', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	await expect.element(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
});

test('its action starts the run from any page, with no move to another', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	analysisResponse = STALE_ANALYSIS;
	post.mockResolvedValue({ data: { workflow_run_id: 'wf2' }, error: undefined });
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: 'Update analysis' }).click();
	await expect
		.poll(() => post.mock.calls[0]?.[0])
		.toBe('/api/v1/projects/{project_id}/workflow-runs');
	expect(goto).not.toHaveBeenCalled();
	await chip(screen).click();
	expect(currentRun.panelOpen).toBe(true);
});

test('only the report out of date: it says so and updates it alone', async () => {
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
	post.mockResolvedValue({ data: { workflow_run_id: 'wf2' }, error: undefined });
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Report out of date/);
	await screen.getByRole('button', { name: 'Update report' }).click();
	await expect
		.poll(() => post.mock.calls[0]?.[1].body)
		.toMatchObject({ scope: 'phase_only', start_phase: 'report_generation' });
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
	await expect.element(chip(screen)).toMatchTextContent(/Up to date/);
	expect(chip(screen).element()).toBe(node);
	expect(screen.getByRole('button', { name: 'Cancel' }).query()).toBeNull();
});

test('a run that ends on another page has the project’s workspace read again', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient();
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	const before = reads('/workspace');
	workflowResponse = { ...RUNNING_WORKFLOW, status: 'succeeded' };
	await client.invalidateQueries({ queryKey: queryKeys.projectWorkflowState('p1') });
	await expect.poll(() => reads('/workspace')).toBeGreaterThan(before);
});

test('a phase that ends has the workspace and the analysis state read again', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	workflowResponse = RUNNING_WORKFLOW;
	const client = new QueryClient();
	const areas = queryKeys.areaSummary('p1', 'rs-area');
	const region = queryKeys.layerGeojson('p1', 'region', 'h1');
	client.setQueryData(areas, {});
	client.setQueryData(region, {});
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	const before = { state: reads('/analysis/state'), workspace: reads('/workspace') };
	const [indicators] = RUNNING_WORKFLOW.phases;
	workflowResponse = {
		...RUNNING_WORKFLOW,
		phases: [
			{ ...indicators, status: 'succeeded' },
			{ ...indicators, id: 'ph2', phase_key: 'report_generation', position: 200 }
		]
	};
	await client.invalidateQueries({ queryKey: queryKeys.projectWorkflowState('p1') });
	await expect.poll(() => reads('/workspace')).toBeGreaterThan(before.workspace);
	await expect
		.poll(() => reads('/analysis/state'), { timeout: 1000 })
		.toBeGreaterThan(before.state);
	expect(client.getQueryState(areas)?.isInvalidated).toBe(true);
	expect(client.getQueryState(region)?.isInvalidated).toBe(true);
});

test('a run that starts while on Data flips the chip to running with no remount', async () => {
	await page.viewport(1280, 800);
	pageState.url.pathname = '/projects/p1/data';
	const client = new QueryClient();
	const screen = await render(AppTopBarHarness, { client });
	await expect.element(chip(screen)).toMatchTextContent(/Up to date/);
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

test.each([1280, 414])('%i px: one live region for the run, on Analysis too', async (width) => {
	await page.viewport(width, 800);
	pageState.url.pathname = '/projects/p1/analysis';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = await render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(chip(screen)).toMatchTextContent(/Computing indicators/);
	expect(
		screen.container.querySelectorAll('[role="status"]:not([aria-hidden="true"])')
	).toHaveLength(1);
});
