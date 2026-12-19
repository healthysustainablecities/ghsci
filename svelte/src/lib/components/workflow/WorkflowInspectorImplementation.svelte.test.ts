// The run log's step list. Ported from the deleted WorkflowStatusBar suite,
// which reached these rows through its Details panel.
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

import type { WorkflowPhaseView } from './model';
import WorkflowInspectorImplementation from './WorkflowInspectorImplementation.svelte';

// A running row shows `now - startedAt`: pin the clock (Date only; timers real).
const NOW = Date.parse('2026-08-04T10:00:00Z');
afterEach(() => vi.useRealTimers());
beforeEach(() => page.viewport(1280, 800));

const computing: WorkflowPhaseView = {
	key: 'indicator_computation',
	label: 'Compute indicators',
	status: 'running',
	freshness: 'missing',
	stepsTotal: 10,
	stepsDone: 3,
	warningCount: 1,
	tasks: [{ key: 'indicator:population', label: 'Population density', status: 'running' }]
};
const prepared: WorkflowPhaseView = {
	key: 'data_preparation',
	label: 'Prepare data',
	status: 'succeeded',
	freshness: 'current',
	stepsTotal: 4,
	stepsDone: 4
};
const show = (phases: WorkflowPhaseView[]) =>
	render(WorkflowInspectorImplementation, { title: 'Run log', phases });

test('a running phase lists its count, its warnings and its steps, and offers no run', async () => {
	const screen = await show([computing]);
	await expect.element(screen.getByText('3 of 10 done')).toBeInTheDocument();
	await expect.element(screen.getByText('1 warning')).toBeInTheDocument();
	await expect.element(screen.getByText('Population density')).toBeInTheDocument();
	// "Attempt 1" is what every row said before it had anything to say.
	await expect
		.element(
			screen
				.getByRole('list', { name: 'Compute indicators tasks' })
				.getByText('Running', { exact: true })
		)
		.toBeInTheDocument();
	expect(screen.getByRole('button', { name: /^Run / }).elements()).toHaveLength(0);
});

test('a task row reports its duration, and its attempt only on a retry', async () => {
	vi.setSystemTime(NOW);
	const screen = await show([
		{
			...computing,
			tasks: [
				{
					key: 'loader:osm',
					label: 'OpenStreetMap extract',
					status: 'running',
					attempt: 2,
					startedAt: new Date(NOW - 45_000).toISOString()
				},
				{
					key: 'loader:region',
					label: 'Study region',
					status: 'succeeded',
					attempt: 1,
					startedAt: '2026-08-04T10:00:00+00:00',
					completedAt: '2026-08-04T10:00:12+00:00'
				}
			]
		}
	]);
	await expect.element(screen.getByText('45s · attempt 2')).toBeInTheDocument();
	await expect.element(screen.getByText('12s', { exact: true })).toBeInTheDocument();
});

test('a task row says its status and its duration, and nothing else', async () => {
	const screen = await show([
		{
			...computing,
			tasks: [
				{
					key: 'bad',
					label: 'Access to convenience',
					status: 'failed',
					startedAt: '2026-08-04T10:00:00+00:00',
					completedAt: '2026-08-04T10:00:04+00:00'
				}
			]
		}
	]);
	await expect.element(screen.getByText('Stopped · 4s')).toBeInTheDocument();
	expect(screen.getByText(/Optional|stop the run/).query()).toBeNull();
});

test('a settled phase reports how long it took', async () => {
	const screen = await show([
		{
			...prepared,
			startedAt: '2026-08-04T10:00:00+00:00',
			completedAt: '2026-08-04T10:04:32+00:00'
		}
	]);
	await expect.element(screen.getByText('4 of 4 done · 4m 32s')).toBeInTheDocument();
});

test('a failed run reads in plain words, with the raw error collapsed', async () => {
	const raw =
		'AnalysisRegionOverlap: computed an overlap fraction of 1.000000237357876, which is materially outside [0, 1].';
	const screen = await show([
		{
			...prepared,
			status: 'failed',
			freshness: 'failed',
			error: `derived.raster_grid.derive: ${raw}`,
			tasks: [
				{ key: 'grid', label: 'Population grid', status: 'failed', error: raw },
				{
					key: 'samples',
					label: 'Sample points',
					status: 'skipped',
					error: "upstream task failed: ['raster_grid']"
				}
			]
		}
	]);
	await expect.element(screen.getByText('Stopped', { exact: true }).first()).toBeVisible();
	await expect
		.element(screen.getByText('An earlier step stopped, so this one did not run.'))
		.toBeVisible();
	await expect.element(screen.getByText(raw)).not.toBeVisible();
	await expect.element(screen.getByText("upstream task failed: ['raster_grid']")).not.toBeVisible();
	expect(screen.getByText(/derived\.raster_grid\.derive/).query()).toBeNull();

	await screen.getByText('Technical details').first().click();
	await expect.element(screen.getByText(raw)).toBeVisible();
});

test("a phase's own error shows, collapsed, when no task carries one", async () => {
	const screen = await show([
		{
			...prepared,
			status: 'failed',
			freshness: 'failed',
			error: 'The run was refused before any step ran.',
			tasks: []
		}
	]);
	await expect
		.element(screen.getByText('The run was refused before any step ran.'))
		.not.toBeVisible();
	await screen.getByText('Technical details').click();
	await expect.element(screen.getByText('The run was refused before any step ran.')).toBeVisible();
});

test('data preparation reads as two numbered stages, each with its count', async () => {
	const screen = await show([
		{
			key: 'data_preparation',
			label: 'Prepare data',
			status: 'running',
			tasks: [
				{ key: 'region', label: 'Boundary', status: 'succeeded', group: 'get' },
				{
					key: 'osm.download',
					label: 'OpenStreetMap',
					status: 'running',
					group: 'get',
					download: { bytesDone: 120_400_000, bytesTotal: 384_857_630 }
				},
				{
					key: 'osm',
					label: 'Map features',
					status: 'pending',
					group: 'build',
					waitingOn: 'OpenStreetMap'
				}
			]
		}
	]);
	const fetched = screen.getByRole('list', { name: '1 · Get data' });
	await expect.element(fetched.getByText('120 / 385 MB · 31%')).toBeVisible();
	await expect
		.element(fetched.getByRole('progressbar', { name: 'OpenStreetMap download' }))
		.toHaveAttribute('aria-valuenow', '31');
	const built = screen.getByRole('list', { name: '2 · Build' });
	await expect.element(built.getByText('Waiting on OpenStreetMap')).toBeVisible();
	await expect.element(screen.getByRole('heading', { name: '1 · Get data' })).toBeVisible();
	await expect.element(screen.getByRole('heading', { name: '2 · Build' })).toBeVisible();
	await expect.element(screen.getByText('1 of 2')).toBeVisible();
	await expect.element(screen.getByText('0 of 1')).toBeVisible();
});

test('a stopped phase spins nothing: what was running stopped, the rest did not run', async () => {
	const screen = await show([
		{
			key: 'data_preparation',
			label: 'Prepare data',
			status: 'failed',
			tasks: [
				{ key: 'region', label: 'Boundary', status: 'succeeded', group: 'get' },
				{
					key: 'ndvi',
					label: 'Sentinel-2 images, year',
					status: 'running',
					group: 'get',
					startedAt: new Date(NOW - 3_840_000).toISOString()
				},
				{ key: 'osm', label: 'Map features', status: 'pending', group: 'build' },
				{ key: 'gtfs', label: 'Transit stops', status: 'skipped', group: 'build' }
			]
		}
	]);
	const fetched = screen.getByRole('list', { name: '1 · Get data' });
	await expect.element(fetched.getByText('Stopped')).toBeVisible();
	expect(fetched.getByText(/1h/).query()).toBeNull();
	const built = screen.getByRole('list', { name: '2 · Build' });
	expect(built.getByText('Not run').elements()).toHaveLength(2);
	expect(screen.getByText('Queued').query()).toBeNull();
});
