import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { userEvent } from 'vitest/browser';

import WorkflowStatusTestHarness from './WorkflowStatusTestHarness.svelte';

const phases = [
	{
		key: 'data_preparation',
		label: 'Prepare project data',
		status: 'succeeded',
		freshness: 'current',
		tasksTotal: 4,
		tasksSucceeded: 4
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
		action: { label: 'Recompute indicators' }
	},
	{
		key: 'report_generation',
		label: 'Generate report',
		status: 'unavailable',
		freshness: 'unavailable'
	}
];

test('shows compact active-phase progress and opens reusable details', async () => {
	const onPhaseAction = vi.fn();
	const screen = render(WorkflowStatusTestHarness, {
		phases,
		onPhaseAction
	});

	const bar = screen.getByTestId('workflow-status-bar');
	await expect.element(bar.getByText('3/10')).toBeInTheDocument();
	await expect.element(bar.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '30');

	await bar.getByRole('button', { name: 'Details' }).click();
	const details = screen.getByTestId('workflow-inspector');
	await expect.element(details).toBeInTheDocument();
	await expect.poll(() => screen.getByRole('dialog').elements()).toHaveLength(0);
	await expect.element(details.getByText('3 of 10 tasks')).toBeInTheDocument();
	await expect.element(details.getByText('1 warning')).toBeInTheDocument();
	await expect.element(details.getByText('Population density')).toBeInTheDocument();
	await expect.element(details.getByText('Running · Attempt 1')).toBeInTheDocument();

	await details.getByRole('button', { name: 'Recompute indicators' }).click();
	expect(onPhaseAction).toHaveBeenCalledWith('indicator_computation');

	await userEvent.keyboard('{Escape}');
	await expect.poll(() => screen.getByTestId('workflow-inspector').elements()).toHaveLength(0);
});
