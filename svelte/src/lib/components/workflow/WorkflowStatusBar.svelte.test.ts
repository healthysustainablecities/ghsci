import { render } from 'vitest-browser-svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { userEvent } from 'vitest/browser';

import WorkflowStatusTestHarness from './WorkflowStatusTestHarness.svelte';

// A running row shows `now - startedAt`, with `now` read at mount and on a 1s
// tick. Against the real clock the expected text holds for under a second after
// the props are built, and the inspector mounts behind a click and a dynamic
// import: on a loaded CI runner that took longer, and the row read "46s" for
// good. Tests that time a running row pin the clock (Date only; timers stay real).
const NOW = Date.parse('2026-08-04T10:00:00Z');
afterEach(() => vi.useRealTimers());

const phases = [
	{
		key: 'data_preparation',
		label: 'Prepare data',
		status: 'succeeded',
		freshness: 'current',
		tasksTotal: 4,
		tasksSucceeded: 4,
		action: { label: 'Run data preparation' }
	},
	{
		key: 'indicator_computation',
		label: 'Compute indicators',
		status: 'running',
		freshness: 'missing',
		tasksTotal: 10,
		tasksSucceeded: 3,
		warningCount: 1,
		tasks: [
			{
				key: 'indicator:population',
				label: 'Population density',
				status: 'running',
				attempt: 1
			}
		],
		action: { label: 'Run indicator computation' }
	},
	{
		key: 'report_generation',
		label: 'Generate report',
		status: 'unavailable',
		freshness: 'unavailable',
		action: {
			label: 'Run report generation',
			disabled: true,
			hint: 'Not available in this version.'
		}
	}
];

// A settled phase row answers "is this output usable?", not "did the run end?".
// The bar used to answer the second question with a word borrowed from the first,
// which is why `current` had to be rewritten into the run-status space before it
// could be labelled at all.
test('a settled phase reports its output, not its run', async () => {
	const screen = await render(WorkflowStatusTestHarness, { phases: [phases[0]] });
	await expect.element(screen.getByText('Up to date')).toBeInTheDocument();
	// "Completed" belongs to the task tier — a run finishing is a different
	// fact from an artefact being usable, and one word for both is the bug.
	expect(screen.getByText('Completed').query()).toBeNull();
	expect(screen.getByText('current').query()).toBeNull();
});

test('a settled phase whose output was invalidated says so', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [{ ...phases[0], freshness: 'stale' }]
	});
	await expect.element(screen.getByText('Out of date')).toBeInTheDocument();
});

// Freshness is a verdict about an artefact and cannot describe a run that never
// produced one; a stopped phase says stopped whatever its stale output claims.
test('a stopped run outranks the freshness verdict', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [{ ...phases[0], status: 'failed', freshness: 'current' }]
	});
	await expect.element(screen.getByText('Stopped')).toBeInTheDocument();
	expect(screen.getByText('Up to date').query()).toBeNull();
});

test('shows compact active-phase progress and opens reusable details', async () => {
	const screen = await render(WorkflowStatusTestHarness, { phases });

	const bar = screen.getByTestId('workflow-status-bar');
	await expect.element(bar.getByText('3 of 10')).toBeInTheDocument();
	await expect
		.element(bar.getByRole('progressbar', { name: 'Compute indicators overall phase progress' }))
		.toHaveAttribute('aria-valuenow', '30');

	await bar.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details).toBeInTheDocument();
	await expect.poll(() => screen.getByRole('dialog').elements()).toHaveLength(0);
	await expect.element(details.getByText('3 of 10 tasks')).toBeInTheDocument();
	await expect.element(details.getByText('1 warning')).toBeInTheDocument();
	await expect.element(details.getByText('Population density')).toBeInTheDocument();
	// "Attempt 1" is what every row said before it had anything to say. A first
	// attempt is the normal case, so silence is the correct report.
	await expect
		.element(
			details
				.getByRole('list', { name: 'Compute indicators tasks' })
				.getByText('Running', { exact: true })
		)
		.toBeInTheDocument();

	// Runs start from the bar's menu only; the panel reports.
	expect(details.getByRole('button', { name: /^Run / }).elements()).toHaveLength(0);

	await userEvent.keyboard('{Escape}');
	await expect.poll(() => screen.getByTestId('workflow-inspector').elements()).toHaveLength(0);
});

test('one split control offers the complete workflow and every lifecycle phase', async () => {
	const onPhaseAction = vi.fn();
	const onAction = vi.fn();
	const screen = await render(WorkflowStatusTestHarness, {
		phases,
		action: { label: 'Run workflow', kind: 'run' },
		onAction,
		onPhaseAction
	});

	await expect.element(screen.getByRole('button', { name: 'Run workflow' })).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Choose workflow run' }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /run complete workflow/i }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('menuitem', { name: /run data preparation/i }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('menuitem', { name: /run indicator computation/i }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('menuitem', { name: /run report generation/i }))
		.toHaveAttribute('data-disabled');
	// What a single-phase run does is printed in the menu, not left to a tooltip.
	await expect.element(screen.getByText('Not available in this version.')).toBeVisible();

	await screen.getByRole('menuitem', { name: /run data preparation/i }).click();
	expect(onPhaseAction).toHaveBeenCalledWith('data_preparation');
});

test('keeps the primary workflow command beside compact progress', async () => {
	const onAction = vi.fn();
	const screen = await render(WorkflowStatusTestHarness, {
		phases,
		action: { label: 'Cancel', kind: 'cancel' },
		onAction
	});

	await screen.getByRole('button', { name: 'Cancel' }).click();
	expect(onAction).toHaveBeenCalledOnce();
	expect(screen.getByRole('button', { name: 'Choose workflow run' }).query()).toBeNull();
	await expect
		.element(screen.getByRole('progressbar', { name: 'Compute indicators overall phase progress' }))
		.toBeInTheDocument();
});

// The running phase is the one thing a glance at the bar has to answer. It used
// to say so with a pulsing coloured dot, which reads as a status, not as work in
// flight; the spinner is the same one the top-bar run pill uses.
test('the executing phase spins and shows how long it has been running', async () => {
	vi.setSystemTime(NOW);
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [{ ...phases[1], startedAt: new Date(NOW - 92_000).toISOString() }]
	});
	await expect.element(screen.getByText('1m 32s')).toBeInTheDocument();
	expect(document.querySelectorAll('.animate-spin')).toHaveLength(1);
});

// A phase that has not started has no start instant to count from, and an
// invented one (the client stamping "now" on first sight) would restart at zero
// on every reload of a run already an hour in.
test('a phase with no server start instant shows no timer', async () => {
	const screen = await render(WorkflowStatusTestHarness, { phases: [phases[1]] });
	await expect.element(screen.getByText('3 of 10')).toBeInTheDocument();
	expect(screen.getByText(/^(\d+m )?\d+s$/).query()).toBeNull();
});

// What a task row owes the user watching a half-hour data preparation: how long
// this step has been going, and — only when it is not the normal case — that it
// is being retried.
test('a task row reports its duration, and its attempt only on a retry', async () => {
	vi.setSystemTime(NOW);
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[1],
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
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details.getByText('45s · attempt 2')).toBeInTheDocument();
	await expect.element(details.getByText('12s', { exact: true })).toBeInTheDocument();
});

// A task row says what this task is doing and how long it has taken. Everything
// else the panel already answers one level up: "Optional" restated the kind on a
// succeeded row, and on a failed one it narrated an outcome visible in the phase
// row above it.
test('a task row says its status and its duration, and nothing else', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[1],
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
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details.getByText('Stopped · 4s')).toBeInTheDocument();
	expect(details.getByText(/Optional|stop the run/).query()).toBeNull();
});

// Same total the inspector shows, on the bar itself — so "how long did indicators
// take last time" does not cost a panel open.
test('a settled phase trails its total run time in the bar', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[0],
				startedAt: '2026-08-04T10:00:00+00:00',
				completedAt: '2026-08-04T10:04:32+00:00'
			}
		]
	});

	const bar = screen.getByTestId('workflow-status-bar');
	await expect.element(bar.getByText('4m 32s')).toBeInTheDocument();
});

// The phase's own total. Its task rows carried durations, but adding eight of
// them up is not a total — the gaps between tasks belong to the phase too.
test('a settled phase reports how long it took', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[0],
				startedAt: '2026-08-04T10:00:00+00:00',
				completedAt: '2026-08-04T10:04:32+00:00'
			}
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details.getByText('4 of 4 tasks completed · 4m 32s')).toBeInTheDocument();
});

// The raw error is for an operator: the status already says the step stopped and
// the failure card says why. It stays one click away, collapsed — and the phase's
// own copy of the failing task's error is not printed a second time.
test('a failed run reads in plain words, with the raw error collapsed', async () => {
	const raw =
		'AnalysisRegionOverlap: computed an overlap fraction of 1.000000237357876, which is materially outside [0, 1].';
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[0],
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
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details.getByText('Stopped', { exact: true }).first()).toBeVisible();
	await expect
		.element(details.getByText('An earlier step stopped, so this one did not run.'))
		.toBeVisible();
	await expect.element(details.getByText(raw)).not.toBeVisible();
	await expect
		.element(details.getByText("upstream task failed: ['raster_grid']"))
		.not.toBeVisible();
	expect(details.getByText(/derived\.raster_grid\.derive/).query()).toBeNull();

	await details.getByText('Technical details').first().click();
	await expect.element(details.getByText(raw)).toBeVisible();
});

test("a phase's own error shows, collapsed, when no task carries one", async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				...phases[0],
				status: 'failed',
				freshness: 'failed',
				error: 'The run was refused before any step ran.',
				tasks: []
			}
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect
		.element(details.getByText('The run was refused before any step ran.'))
		.not.toBeVisible();
	await details.getByText('Technical details').click();
	await expect.element(details.getByText('The run was refused before any step ran.')).toBeVisible();
});

test('data preparation lists its sources apart from its processing steps', async () => {
	const screen = await render(WorkflowStatusTestHarness, {
		phases: [
			{
				key: 'data_preparation',
				label: 'Prepare data',
				status: 'running',
				tasks: [
					{ key: 'region', label: 'Load boundary', status: 'succeeded', group: 'setup' },
					{
						key: 'osm.download',
						label: 'OpenStreetMap',
						status: 'running',
						group: 'sources',
						download: { bytesDone: 120_400_000, bytesTotal: 384_857_630 }
					},
					{
						key: 'osm',
						label: 'Prepare study area',
						status: 'pending',
						group: 'processing',
						waitingOn: 'OpenStreetMap'
					}
				]
			}
		]
	});

	await screen.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	const sources = details.getByRole('list', { name: 'Prepare data sources' });
	await expect.element(sources.getByText('120 / 385 MB · 31%')).toBeVisible();
	await expect
		.element(sources.getByRole('progressbar', { name: 'OpenStreetMap download' }))
		.toHaveAttribute('aria-valuenow', '31');
	const processing = details.getByRole('list', { name: 'Prepare data processing' });
	await expect.element(processing.getByText('Waiting on OpenStreetMap')).toBeVisible();
	await expect.element(details.getByText('Setup')).toBeVisible();
});
