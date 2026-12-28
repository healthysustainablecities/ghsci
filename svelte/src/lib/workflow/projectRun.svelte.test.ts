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
		diagnostics: { failed_steps: [], root_incident: null } as unknown,
		/** Reads that get no answer, by the end of their address. */
		down: [] as string[],
		reset: () => {}
	};
	const answer = (data: unknown) => ({ data, error: undefined, response: new Response() });
	const api = {
		GET: vi.fn(async (path: string) => {
			if (server.down.some((end) => path.endsWith(end))) throw new TypeError('Failed to fetch');
			if (path.endsWith('/analysis/state')) return answer(server.analysis);
			if (path.endsWith('/workflow-state')) return answer(server.workflow);
			if (path.endsWith('/workspace'))
				return answer({
					actions: ['update_workflow', 'cancel_workflow'],
					map_indicators: { items: [] },
					city_indicators: { items: [] },
					area_indicators: { items: [] }
				});
			if (path.endsWith('/diagnostics')) return answer(server.diagnostics);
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
vi.mock('$app/state', async () => ({
	page: (await import('../../routes/projects/[project_id]/pageMock.svelte.js')).page
}));
vi.mock('#lib/api/client.js', () => ({ api }));
vi.mock('#lib/settings/readiness.js', () => ({
	getProjectReadiness: () => ({ complete: true, missingRequired: [] })
}));
vi.mock('svelte-sonner', () => ({ toast }));

import InClient from '#lib/test/InClient.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { phaseState, type WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { setUrl } from '../../routes/projects/[project_id]/pageMock.svelte.js';
import { tick } from 'svelte';
import { createProjectRun, type ProjectRun } from './projectRun.svelte.js';

function own(
	client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
): ProjectRun {
	let run!: ProjectRun;
	render(InClient, {
		client,
		setup: () => void (run = createProjectRun('p1'))
	});
	return run;
}
const starts = () => api.POST.mock.calls.filter(([path]) => !path.endsWith('/reset'));

beforeEach(() => {
	api.POST.mockClear();
	toast.error.mockClear();
	server.workflow = null;
	server.down = [];
	server.diagnostics = { failed_steps: [], root_incident: null };
	setUrl('/projects/p1');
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

const GOING = {
	workflow_run_id: 'w1',
	status: 'running',
	phases: [{ phase_key: 'data_preparation', status: 'running', in_run: true, tasks: [] }]
};

test.each([['/workspace'], ['/analysis/state'], ['/workspace', '/analysis/state']])(
	'a run that answers is not offline, and can be cancelled, without %s %s',
	async (...down) => {
		server.workflow = GOING;
		server.down = down.filter(Boolean);
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const run = own(client);
		await expect.poll(() => run.status.condition).toBe('busy');
		await expect.poll(() => run.status.ask).toMatchObject({ kind: 'cancel', disabled: false });
		// Every read has answered or failed by now, and it still holds.
		await expect.poll(() => client.isFetching()).toBe(0);
		expect(run.notice).toBeNull();
		expect(run.status.ask).toMatchObject({ kind: 'cancel', disabled: false });
	}
);

test('a run whose own state cannot be read is offline', async () => {
	server.workflow = GOING;
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const run = own(client);
	await expect.poll(() => run.status.condition).toBe('busy');
	server.down = ['/workflow-state'];
	await client.invalidateQueries();
	await expect.poll(() => run.notice?.kind).toBe('offline');
	expect(run.status.ask).toBeNull();
});

test('with no run going, a state that cannot be read is offline', async () => {
	server.down = ['/analysis/state'];
	const run = own();
	await expect.poll(() => run.notice?.kind).toBe('offline');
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

const failedRun = (phases: [string, string][], over: object = {}) => ({
	workflow_run_id: 'w1',
	status: 'failed',
	phases: phases.map(([phase_key, status]) => ({
		id: `r-${phase_key}`,
		phase_key,
		status,
		in_run: true,
		tasks: []
	})),
	...over
});

test('a failure its settings caused offers no run, until the settings change', async () => {
	server.workflow = failedRun([['data_preparation', 'failed']]);
	server.diagnostics = {
		root_incident: null,
		failed_steps: [
			{
				task_id: 't1',
				node_ref: 'OpenStreetMap.osm.raw_fetch',
				incident_id: 'i1',
				error_code: 'expectation_failure',
				error_subtype: 'osm_source_coverage_insufficient',
				user_message: '',
				technical_summary: ''
			}
		]
	};
	const before = server.analysis;
	server.analysis = {
		...before,
		overall_status: 'failed',
		last_failed_phase_run_id: 'r-data_preparation'
	};
	const stuck = own();
	await expect.poll(() => stuck.status.headline).toBe("Last run didn't finish");
	await expect.poll(() => stuck.stuckPhase).toBe('data_preparation');
	expect(stuck.status.ask).toBeNull();

	server.analysis = { ...before, last_failed_phase_run_id: null };
	const changed = own();
	await expect.poll(() => changed.status.ask).toMatchObject({ kind: 'run', label: 'Run again' });
	expect(changed.stuckPhase).toBeNull();
	server.analysis = before;
});

test('a run that failed as its results were published can be run again', async () => {
	server.workflow = failedRun([['data_preparation', 'succeeded']]);
	const run = own();
	await expect.poll(() => run.status.ask).toMatchObject({ kind: 'run', label: 'Run again' });
});

test('each request to run, one after the other, starts a run', async () => {
	own();
	for (const count of [1, 2]) {
		setUrl('/projects/p1?autorun=1');
		await expect.poll(() => starts().length).toBe(count);
		setUrl('/projects/p1');
		await tick();
	}
});
