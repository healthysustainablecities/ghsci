import { QueryObserver } from '@tanstack/svelte-query';
import { afterEach, describe, expect, test, vi } from 'vitest';

// The options are what is under test; TanStack's own polling is not.
vi.mock('@tanstack/svelte-query', async (importOriginal) => ({
	...(await importOriginal<typeof import('@tanstack/svelte-query')>()),
	createQuery: (options: () => unknown) => options()
}));

import { sweepStatusQuery } from '#lib/admin/usersData.svelte.js';
import { analysisStateQuery } from '#lib/api/analysis.js';
import { layersManifestQuery } from '#lib/api/layers.js';
import {
	customAreasPreviewQuery,
	gtfsCandidatesQuery,
	gtfsDaysQuery,
	gtfsDownloadQuery,
	placeSearchQuery,
	projectCardsQuery,
	regionPreviewQuery
} from '#lib/api/queries.js';
import { createAppQueryClient, refetchFailedReads } from '#lib/api/queryClient.js';
import { ApiProblemError } from '#lib/api/submit.js';
import { projectWorkspaceQuery } from '#lib/api/workspace.js';
import {
	projectWorkflowStateQuery,
	workflowRunDetailQuery,
	type WorkflowState
} from '#lib/api/workflow.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';

type State = { status: string; error?: unknown; errorUpdateCount?: number; data?: unknown };
type Interval = (query: { state: State }) => number | false;

const intervalOf = (options: unknown) => (options as { refetchInterval: Interval }).refetchInterval;

const failure = (status?: number, code?: string) =>
	status === undefined ? new TypeError('Failed to fetch') : new ApiProblemError({ code }, status);

/** `times` failures in a row, the last with `error`. */
const failed = (error: unknown, times = 1) => ({
	state: { status: 'error', error, errorUpdateCount: times }
});
const read = (data?: unknown) => ({
	state: { status: 'success', error: null, errorUpdateCount: 0, data }
});

const during = (status: string) => {
	workflowActivity.state = { status } as WorkflowState;
};
afterEach(() => {
	workflowActivity.state = null;
});

/** Every read of the app: those with a cadence of their own, and the default. */
const reads: [string, () => unknown][] = [
	['workspace', () => projectWorkspaceQuery(() => 'p1')],
	['analysis state', () => analysisStateQuery(() => 'p1')],
	['layers manifest', () => layersManifestQuery(() => 'p1')],
	['workflow state', () => projectWorkflowStateQuery(() => 'p1')],
	[
		'run detail',
		() =>
			workflowRunDetailQuery(
				() => 'w1',
				() => true
			)
	],
	['project cards', () => projectCardsQuery()],
	['timetable download', () => gtfsDownloadQuery(() => ({ projectId: 'p1', downloadId: 'd1' }))],
	['storage sweep', () => sweepStatusQuery(() => true)],
	['any other read', () => createAppQueryClient().getDefaultOptions().queries]
];

describe.each(reads)('the %s, after a failed read,', (_, options) => {
	test.each([
		['a 500', failure(500), 1500],
		['no answer', failure(), 1500],
		['a run holding the project', failure(409, 'pipeline_running'), 1500],
		['data that is gone', failure(409, 'precondition_failed'), false],
		['a layer to compute again', failure(409, 'grid_layer_unavailable'), false],
		['no study area yet', failure(409, 'gtfs_no_study_area'), false],
		['a database in use', failure(409, 'db_locked'), 1500],
		['a 404', failure(404), false]
	])('is asked again or not: %s', (_case, error, expected) => {
		expect(intervalOf(options())(failed(error))).toBe(expected);
	});

	test('waits longer after each failure in a row, up to 30 s', () => {
		const interval = intervalOf(options());
		expect([1, 2, 3, 4, 5, 6, 40].map((n) => interval(failed(failure(500), n)))).toEqual([
			1500, 3000, 6000, 12_000, 24_000, 30_000, 30_000
		]);
	});

	test('waits at most 5 s for a run to let go', () => {
		const interval = intervalOf(options());
		expect(interval(failed(failure(409, 'pipeline_running'), 6))).toBe(5000);
	});

	test('starts over after an answer', () => {
		const interval = intervalOf(options());
		// One query over its life: TanStack never resets its count of errors.
		const query: { state: State } = failed(failure(500), 6);
		expect(interval(query)).toBe(30_000);
		query.state = {
			status: 'success',
			error: null,
			errorUpdateCount: 6
		};
		interval(query);
		query.state = { status: 'error', error: failure(500), errorUpdateCount: 7 };
		expect(interval(query)).toBe(1500);
	});
});

describe.each([
	['workspace', () => projectWorkspaceQuery(() => 'p1')],
	['analysis state', () => analysisStateQuery(() => 'p1')]
])('the %s', (_, options) => {
	test('is read again every 5 s during a run, and not at rest', () => {
		expect(intervalOf(options())(read())).toBe(false);
		during('running');
		expect(intervalOf(options())(read())).toBe(5000);
	});
});

test('a read keeps the cadence of what it answers', () => {
	const at = (options: unknown, data: unknown) => intervalOf(options)(read(data));
	const state = projectWorkflowStateQuery(() => 'p1');
	expect(at(state, { status: 'running' })).toBe(1500);
	expect(at(state, { status: 'succeeded' })).toBe(false);
	expect(at(state, null)).toBe(false);
	const layers = layersManifestQuery(() => 'p1');
	expect(at(layers, { pipeline_running: true })).toBe(2500);
	expect(at(layers, {})).toBe(false);
	expect(at(projectCardsQuery(), [{ status: 'running' }])).toBe(10_000);
	expect(at(projectCardsQuery(), [])).toBe(false);
});

test.each([
	['place search', () => placeSearchQuery(() => null)],
	['region preview', () => regionPreviewQuery(() => null)],
	['custom areas preview', () => customAreasPreviewQuery(() => null)],
	[
		'timetable search',
		() => gtfsCandidatesQuery(() => ({ projectId: 'p1', region: null, q: '', enabled: true }))
	],
	['timetable days', () => gtfsDaysQuery(() => ({ projectId: 'p1', draft: null, enabled: true }))]
])('%s asks a service outside the app: never by itself after a failure', (_, query) => {
	expect((query() as unknown as { refetchInterval: unknown }).refetchInterval).toBe(false);
});

test('asking again for what failed leaves alone what is being asked, and what only a person asks', async () => {
	const client = createAppQueryClient();
	const asked: string[] = [];
	const watch = (name: string, extra: object = {}) =>
		new QueryObserver(client, {
			queryKey: [name],
			retry: false,
			queryFn: () => {
				asked.push(name);
				return Promise.reject(new TypeError('Failed to fetch'));
			},
			...extra
		}).subscribe(() => {});
	const stops = [
		watch('failed'),
		watch('under way'),
		watch('by a person', { refetchInterval: false })
	];
	await vi.waitFor(() => expect(client.isFetching()).toBe(0));
	asked.length = 0;
	const again = client.refetchQueries({ queryKey: ['under way'] });
	await Promise.all([again, refetchFailedReads(client)]);
	expect(asked.sort()).toEqual(['failed', 'under way']);
	stops.forEach((stop) => stop());
	client.clear();
});
