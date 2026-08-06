import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The bar calls projectsQuery() → api.GET('/api/v1/projects'); goto() for project
// management actions; and reads page.url.pathname for the active highlight.
const { get, put, goto, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	put: vi.fn(),
	goto: vi.fn(),
	pageState: { url: { pathname: '/projects/p1/analysis' } }
}));
vi.mock('$lib/api/client', () => ({ api: { GET: get, PUT: put } }));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState }));

import AppTopBarHarness from './AppTopBarHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { workflowActivity } from '$lib/workflow/activity.svelte';

let workflowResponse: unknown = null;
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
			tasks_total: 10,
			tasks_succeeded: 3,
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
	goto.mockReset();
	put.mockResolvedValue({ error: undefined, response: { status: 200 } });
	workflowResponse = null;
	get.mockImplementation((url: string) => {
		if (url === '/api/v1/projects/{project_id}/workflow-state')
			return Promise.resolve({ data: workflowResponse, error: undefined });
		if (url === '/api/v1/projects') return Promise.resolve({ data: PROJECTS, error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Alpha City', codename: 'alpha' };
	workflowActivity.state = null;
	pageState.url.pathname = '/projects/p1/analysis';
});

test('keeps contextual routes out of the top bar and puts project settings on the right', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	const utilities = screen.getByTestId('utility-actions');
	await expect.element(utilities.getByRole('link', { name: 'Settings' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Analysis' }).query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Data' }).query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Parity check' }).query()).toBeNull();
});

test('project settings links to the settings workspace and highlights every settings route', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('utility-actions').getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('href', '/projects/p1/settings/general');
	await expect
		.element(screen.getByRole('link', { name: 'Settings' }))
		.toHaveAttribute('aria-current', 'page');
});

test('the project name is a link to that project’s Overview', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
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
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: 'Alpha City' }))
		.toHaveAttribute('aria-current', 'page');
});

test('the project switcher opens and lists the other projects', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect.element(screen.getByText('Beta City')).toBeInTheDocument();
	await expect.element(screen.getByText(/^beta$/i)).not.toBeInTheDocument();
});

test('switching project navigates to the same section under the new project', async () => {
	pageState.url.pathname = '/projects/p1/settings/network';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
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
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /beta city/i }).click();
	expect(goto).toHaveBeenCalledWith('/projects/p2');
});

test('selecting the project already in the address is a no-op', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /alpha city/i }).click();
	expect(goto).not.toHaveBeenCalled();
});

test('project menu exposes explicit switch and create actions', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /switch project/i }))
		.toBeInTheDocument();
	await expect.element(screen.getByRole('menuitem', { name: /new project/i })).toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /switch project/i }).click();
	expect(goto).toHaveBeenCalledWith('/?projects');
});

test('"New project…" routes to project creation', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /switch project/i }).click();
	await screen.getByRole('menuitem', { name: /new project/i }).click();
	expect(goto).toHaveBeenCalledWith('/?new-project');
});

test('"Close project" clears the open project and returns to the selector', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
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

test('no project open → only the brand (no section nav, no switcher)', async () => {
	projectStore.id = '';
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByRole('link', { name: 'GHSCI' })).toBeInTheDocument();
	expect(screen.getByRole('link', { name: 'Explore' }).query()).toBeNull();
});

test('a run in flight shows the badge on a route that does NOT own it', async () => {
	pageState.url.pathname = '/projects/p1/settings/general'; // does not own any run
	workflowResponse = RUNNING_WORKFLOW;
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('run-badge')).toBeInTheDocument();
});

test('the badge is suppressed on the route that OWNS the run (no duplicate)', async () => {
	pageState.url.pathname = '/projects/p1/analysis'; // the indicator run's owner route
	workflowResponse = RUNNING_WORKFLOW;
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});

test('no run badge when idle', async () => {
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});

test('clicking the run badge always routes to the analysis workspace', async () => {
	pageState.url.pathname = '/projects/p1/settings/general';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	await screen.getByTestId('run-badge').click();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis');
});

test('a workflow run on /analysis is owned there (no duplicate badge)', async () => {
	pageState.url.pathname = '/projects/p1/analysis';
	workflowResponse = RUNNING_WORKFLOW;
	const screen = render(AppTopBarHarness, { client: new QueryClient() });
	expect(screen.getByTestId('run-badge').query()).toBeNull();
});
