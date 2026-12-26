// The run's owner: what it asks of the server, and for which project.
import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const { api, server, toast } = vi.hoisted(() => {
	const part = { status: 'stale', reason_codes: [], affected: [] };
	const server = {
		analysis: {
			overall_status: 'stale',
			reasons: [],
			map_layers: part,
			indicators: part,
			results: part,
			reports: part
		} as Record<string, unknown>,
		workflow: null as unknown,
		reset: () => {}
	};
	const answer = (data: unknown) => ({ data, error: undefined, response: new Response() });
	const api = {
		GET: vi.fn(async (path: string) => {
			if (path.endsWith('/analysis/state')) return answer(server.analysis);
			if (path.endsWith('/workflow-state')) return answer(server.workflow);
			if (path.endsWith('/workspace'))
				return answer({
					actions: ['update_workflow', 'cancel_workflow'],
					map_indicators: { items: [] },
					city_indicators: { items: [] },
					area_indicators: { items: [] }
				});
			return answer({ items: [] });
		}),
		POST: vi.fn(async (path: string, _options: unknown) => {
			if (path.endsWith('/reset'))
				await new Promise<void>((resolve) => (server.reset = () => resolve()));
			return answer({ workflow_run_id: 'w1' });
		}),
		PUT: vi.fn(async () => answer({}))
	};
	return { api, server, toast: { error: vi.fn(), info: vi.fn() } };
});
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/projects/p1') } }));
vi.mock('#lib/api/client.js', () => ({ api }));
vi.mock('svelte-sonner', () => ({ toast }));

import InClient from '#lib/test/InClient.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { phaseState, type WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { createProjectRun, type ProjectRun } from './projectRun.svelte.js';

function own(): ProjectRun {
	let run!: ProjectRun;
	render(InClient, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
		setup: () => void (run = createProjectRun('p1'))
	});
	return run;
}
const starts = () => api.POST.mock.calls.filter(([path]) => !path.endsWith('/reset'));

beforeEach(() => {
	api.POST.mockClear();
	toast.error.mockClear();
	server.workflow = null;
	projectStore.id = 'p1';
	projectStore.syncStatus = 'synced';
});

test('a rebuild left for another project still builds its own, and not the other', async () => {
	const run = own();
	const rebuilt = run.rebuild();
	await expect.poll(() => api.POST.mock.calls.length).toBe(1);
	projectStore.id = 'p2';
	projectStore.syncStatus = 'error';
	server.reset();
	await rebuilt;
	expect(starts()).toHaveLength(1);
	expect(JSON.stringify(starts()[0][1])).toContain('"project_id":"p1"');
	expect(toast.error).not.toHaveBeenCalled();
});

test('settings that were not saved start no run', async () => {
	const run = own();
	const saved = vi.spyOn(projectStore, 'saved').mockResolvedValue(false);
	await run.act('run');
	saved.mockRestore();
	expect(starts()).toHaveLength(0);
	expect(toast.error).toHaveBeenCalledWith(
		'Could not save your settings, so the analysis was not started.'
	);
});

test('says it is loading until both of its reads have answered', async () => {
	const run = own();
	expect(run.status.headline).toBe('Loading');
	await expect.poll(() => run.status.headline).not.toBe('Loading');
});

test('a run being stopped cannot be cancelled again', async () => {
	server.workflow = {
		workflow_run_id: 'w1',
		status: 'cancelling',
		phases: [{ phase_key: 'data_preparation', status: 'running', in_run: true, tasks: [] }]
	};
	const run = own();
	await expect.poll(() => run.status.headline).toBe('Cancelling the run');
	await expect.poll(() => run.status.ask).toMatchObject({ kind: 'cancel', disabled: true });
});

test('what a run has not reached is waiting, and in an earlier run never started', async () => {
	const phase = (phase_key: string, status: string, freshness: string) => ({
		phase_key,
		status,
		freshness,
		in_run: true,
		tasks: []
	});
	const workflow = {
		workflow_run_id: 'w1',
		status: 'running',
		phases: [
			phase('data_preparation', 'running', 'stale'),
			phase('indicator_computation', 'blocked', 'stale')
		]
	};
	server.workflow = workflow;
	const run = own();
	const compute = (phases: WorkflowPhaseView[]) =>
		phaseState(phases.find((one) => one.key === 'indicator_computation')!);
	await expect.poll(() => compute(run.phases)).toEqual({ label: 'Waiting', condition: 'none' });
	const earlier = run.viewOfRun({ ...workflow, status: 'failed' } as never);
	expect(compute(earlier)).toEqual({ label: 'Not started', condition: 'none' });
});
