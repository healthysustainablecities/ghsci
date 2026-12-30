// The root layout owns the open project's run, so the top bar's pill is there on
// every page, those outside a project too.
import { render } from 'vitest-browser-svelte';
import { createRawSnippet } from 'svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get, PUT: vi.fn(), POST: vi.fn() } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn(), onNavigate: vi.fn() }));
vi.mock('$app/state', async () => ({
	...(await import('./projects/[project_id]/pageMock.svelte')),
	navigating: { to: null },
	updated: { current: false }
}));

import { projectStore } from '#lib/stores/project.svelte.js';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import { setUrl } from './projects/[project_id]/pageMock.svelte';
import Layout from './+layout.svelte';

const RUNNING = {
	workflow_run_id: 'wf1',
	status: 'running',
	scope: 'required',
	target_phase: 'indicator_computation',
	error: null,
	phases: []
};

beforeEach(async () => {
	await page.viewport(1280, 800);
	get.mockReset();
	get.mockImplementation((url: string) =>
		Promise.resolve(
			url === '/api/v1/auth/me'
				? { data: undefined, error: {}, response: { status: 404 } }
				: {
						data: url.endsWith('/workflow-state') ? RUNNING : undefined,
						error: undefined
					}
		)
	);
	projectStore.id = 'p1';
	currentRun.panelOpen = false;
});

const show = () =>
	render(Layout, { children: createRawSnippet(() => ({ render: () => '<div></div>' })) });
const pill = () => document.querySelector('#run-details');

test('the run pill stays on a page outside the project, and goes with the project', async () => {
	setUrl('/preferences/appearance');
	await show();
	await expect.poll(pill).not.toBeNull();
	// The browser tab's title says the run too.
	await expect.poll(() => document.title).toMatch(/^\(/);

	currentRun.open();
	projectStore.close();
	await expect.poll(pill).toBeNull();
	expect(currentRun.current).toBeNull();
	expect(currentRun.panelOpen).toBe(false);
	await expect.poll(() => workflowActivity.state).toBeNull();
	await expect.poll(() => document.title).not.toMatch(/^\(/);
});

test('a project’s run is not on the address of another, and follows the switch', async () => {
	setUrl('/projects/p1');
	await show();
	await expect.poll(() => currentRun.current?.projectId).toBe('p1');

	// On the way to p2, which is not open yet: p1's run must not act on p2's address.
	setUrl('/projects/p2?autorun=1');
	await expect.poll(() => currentRun.current).toBeNull();

	projectStore.id = 'p2';
	await expect.poll(() => currentRun.current?.projectId).toBe('p2');
});
