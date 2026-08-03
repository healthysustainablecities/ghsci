import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { userEvent } from 'vitest/browser';

import WorkflowStatusTestHarness from './WorkflowStatusTestHarness.svelte';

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
				attempt: 1,
				required: true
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
			title: 'Report generation is not implemented in this version'
		}
	}
];

// A settled phase row answers "is this output usable?", not "did the run end?".
// The bar used to answer the second question with a word borrowed from the first,
// which is why `current` had to be rewritten into the run-status space before it
// could be labelled at all.
test('a settled phase reports its output, not its run', async () => {
	const screen = render(WorkflowStatusTestHarness, { phases: [phases[0]] });
	await expect.element(screen.getByText('Up to date')).toBeInTheDocument();
	// "Complete" belongs to the task tier now — a run finishing is a different
	// fact from an artefact being usable, and one word for both is the bug.
	expect(screen.getByText('Complete').query()).toBeNull();
	expect(screen.getByText('current').query()).toBeNull();
});

test('a settled phase whose output was invalidated says so', async () => {
	const screen = render(WorkflowStatusTestHarness, {
		phases: [{ ...phases[0], freshness: 'stale' }]
	});
	await expect.element(screen.getByText('Out of date')).toBeInTheDocument();
});

// Freshness is a verdict about an artefact and cannot describe a run that never
// produced one; a stopped phase says stopped whatever its stale output claims.
test('a stopped run outranks the freshness verdict', async () => {
	const screen = render(WorkflowStatusTestHarness, {
		phases: [{ ...phases[0], status: 'failed', freshness: 'current' }]
	});
	await expect.element(screen.getByText('Stopped')).toBeInTheDocument();
	expect(screen.getByText('Up to date').query()).toBeNull();
});

test('shows compact active-phase progress and opens reusable details', async () => {
	const onPhaseAction = vi.fn();
	const screen = render(WorkflowStatusTestHarness, {
		phases,
		onPhaseAction
	});

	const bar = screen.getByTestId('workflow-status-bar');
	await expect.element(bar.getByText('3/10')).toBeInTheDocument();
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
	await expect.element(details.getByText('Running · Attempt 1')).toBeInTheDocument();

	await details.getByRole('button', { name: 'Run indicator computation' }).click();
	expect(onPhaseAction).toHaveBeenCalledWith('indicator_computation');

	await userEvent.keyboard('{Escape}');
	await expect.poll(() => screen.getByTestId('workflow-inspector').elements()).toHaveLength(0);
});

test('one split control offers the complete workflow and every lifecycle phase', async () => {
	const onPhaseAction = vi.fn();
	const onAction = vi.fn();
	const screen = render(WorkflowStatusTestHarness, {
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

	await screen.getByRole('menuitem', { name: /run data preparation/i }).click();
	expect(onPhaseAction).toHaveBeenCalledWith('data_preparation');
});

test('keeps the primary workflow command beside compact progress', async () => {
	const onAction = vi.fn();
	const screen = render(WorkflowStatusTestHarness, {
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
