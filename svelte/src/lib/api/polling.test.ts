import { afterEach, expect, test, vi } from 'vitest';

// The options are what is under test; TanStack's own polling is not.
vi.mock('@tanstack/svelte-query', () => ({ createQuery: (options: () => unknown) => options() }));

import { analysisStateQuery } from '#lib/api/analysis.js';
import { projectWorkspaceQuery } from '#lib/api/workspace.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import type { WorkflowState } from '#lib/api/workflow.js';

type Interval = number | false;

function workspaceInterval(status: string): Interval {
	const options = projectWorkspaceQuery(() => 'p1') as unknown as {
		refetchInterval: (query: { state: { status: string } }) => Interval;
	};
	return options.refetchInterval({ state: { status } });
}

function analysisInterval(): Interval {
	return (analysisStateQuery(() => 'p1') as unknown as { refetchInterval: Interval })
		.refetchInterval;
}

afterEach(() => {
	workflowActivity.state = null;
});

test('during a run the two heavy reads are asked for every 5 s', () => {
	workflowActivity.state = { status: 'running' } as WorkflowState;
	expect(workspaceInterval('success')).toBe(5000);
	expect(analysisInterval()).toBe(5000);
});

test('a workspace read that failed is tried again every 1.5 s, in a run or not', () => {
	expect(workspaceInterval('error')).toBe(1500);
	workflowActivity.state = { status: 'running' } as WorkflowState;
	expect(workspaceInterval('error')).toBe(1500);
});

test('at rest neither is polled', () => {
	expect(workspaceInterval('success')).toBe(false);
	expect(analysisInterval()).toBe(false);
});
