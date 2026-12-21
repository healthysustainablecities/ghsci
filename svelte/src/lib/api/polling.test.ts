import { afterEach, describe, expect, test, vi } from 'vitest';

// The options are what is under test; TanStack's own polling is not.
vi.mock('@tanstack/svelte-query', () => ({ createQuery: (options: () => unknown) => options() }));

import { analysisStateQuery } from '#lib/api/analysis.js';
import { projectWorkspaceQuery } from '#lib/api/workspace.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import type { WorkflowState } from '#lib/api/workflow.js';

type Interval = number | false;

function interval(
	read: typeof projectWorkspaceQuery | typeof analysisStateQuery,
	status: string
): Interval {
	const options = read(() => 'p1') as unknown as {
		refetchInterval: (query: { state: { status: string } }) => Interval;
	};
	return options.refetchInterval({ state: { status } });
}

afterEach(() => {
	workflowActivity.state = null;
});

describe.each([
	['workspace', projectWorkspaceQuery],
	['analysis state', analysisStateQuery]
])('the %s', (_, read) => {
	test('is read again every 5 s during a run', () => {
		workflowActivity.state = { status: 'running' } as WorkflowState;
		expect(interval(read, 'success')).toBe(5000);
	});

	test('is tried again every 1.5 s after a failure, in a run or not', () => {
		expect(interval(read, 'error')).toBe(1500);
		workflowActivity.state = { status: 'running' } as WorkflowState;
		expect(interval(read, 'error')).toBe(1500);
	});

	test('is not polled at rest', () => {
		expect(interval(read, 'success')).toBe(false);
	});
});
