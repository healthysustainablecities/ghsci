import { queryKeys } from '#lib/api/queryKeys.js';
import { tick } from 'svelte';
import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import type { ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import InClient from '#lib/test/InClient.svelte';
import { createAnalysisResultsController } from './resultsController.svelte.js';

vi.mock('#lib/api/metrics.js', () => ({
	savedDisplay: () => null,
	projectMetricsQuery: () => ({
		data: {
			items: [
				{
					key: 'index',
					label: 'Index',
					display: 'shown',
					grains: [{ slug: 'grid', grain: 'grid_cell' }]
				}
			]
		}
	})
}));
const { summary } = vi.hoisted(() => ({ summary: vi.fn() }));
vi.mock('#lib/api/valuesTransport.js', () => ({
	fetchValueSummary: summary,
	fetchValueClasses: async (_: string, id: string) => ({ resultSetId: id })
}));

function workspace(id: string, status = 'updating', generation = 'p') {
	return {
		project_id: 'project',
		prepared_layers: { generation, status: 'available' },
		map_indicators: {
			status,
			items: id
				? [
						{
							slug: 'grid',
							value_type: 'numeric',
							result_set_id: id,
							raster_url: id + '.json',
							distribution: { city_slug: 'mean' }
						}
					]
				: []
		},
		city_indicators: { status, items: [{ slug: 'mean', result_set_id: 'city-' + id }] }
	} as unknown as ProjectWorkspaceManifest;
}
async function open(credited = true) {
	let data = $state.raw<ProjectWorkspaceManifest | undefined>(workspace('a'));
	let results!: ReturnType<typeof createAnalysisResultsController>;
	summary.mockImplementation(async (_: string, id: string) => ({
		resultSetId: id,
		finiteCount: 1,
		values: new Float64Array([1])
	}));
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	if (credited)
		client.setQueryData(queryKeys.projectAttribution('project', 'p'), { credits: [{}] });
	await render(InClient, {
		client,
		setup: () => {
			results = createAnalysisResultsController(
				() => 'project',
				() => data
			);
		}
	});
	return {
		results,
		client,
		update: (value?: ProjectWorkspaceManifest) => {
			data = value;
		}
	};
}
test('reload during an indicator run paints the listed grid, then replaces it only when its tiles arrive', async () => {
	const { results, update } = await open();
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	expect(results.frame?.city?.result_set_id).toBe('city-a');
	update(workspace('b', 'available'));
	await expect.poll(() => results.stagedFrame?.rasterUrl).toBe('b.json');
	results.tilesReady('a.json');
	expect(results.paintFrame?.rasterUrl).toBe('a.json');
	results.tilesReady('b.json');
	await expect.poll(() => results.frame?.city?.result_set_id).toBe('city-b');
});
test('withdrawal and a changed preparation never hold a previous grid while a read hangs', async () => {
	const { results, update } = await open();
	update(workspace('a', 'available'));
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	summary.mockImplementation(() => new Promise(() => {}));
	update(workspace('b', 'available', 'other'));
	await expect.poll(() => results.frame).toBeNull();
	update(workspace('a', 'available', 'other'));
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	update(undefined);
	await expect.poll(() => results.frame).toBeNull();
});
test('a refused replacement clears the previous result even while updating', async () => {
	const { results, update } = await open();
	update(workspace('a', 'available'));
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	summary.mockRejectedValue(new Error('refused'));
	update(workspace('b'));
	await expect.poll(() => results.failed).toBe(true);
	expect(results.frame).toBeNull();
});

test('a stuck grid request times out and releases the previous frame', async () => {
	const { results, update } = await open();
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	const timeout = new AbortController();
	const deadline = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(timeout.signal);
	try {
		summary.mockImplementation(
			(_project, id, _floor, signal: AbortSignal) =>
				new Promise((_, reject) => {
					signal.addEventListener('abort', () => reject(signal.reason));
				})
		);
		update(workspace('b', 'available'));
		await expect.poll(() => results.refreshing).toBe(true);
		timeout.abort(new DOMException('slow', 'TimeoutError'));
		await expect.poll(() => results.failed).toBe(true);
		expect(results.frame).toBeNull();
	} finally {
		deadline.mockRestore();
	}
});

test('a new ID listed before its raster is written never blanks the previous publication', async () => {
	const { results, update } = await open();
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
	const publishing = workspace('b');
	publishing.map_indicators.items![0].raster_url = null;
	update(publishing);
	await expect.poll(() => summary.mock.calls.some(([, id]) => id === 'b')).toBe(true);
	expect(results.paintFrame?.rasterUrl).toBe('a.json');
	expect(results.refreshing).toBe(true);
	update(workspace('b', 'available'));
	await expect.poll(() => results.stagedFrame?.rasterUrl).toBe('b.json');
	results.tilesReady('b.json');
	await expect.poll(() => results.paintFrame?.rasterUrl).toBe('b.json');
});

function paused(): ProjectWorkspaceManifest {
	return { ...workspace(''), indicator_reads_paused: true, active_workflow_id: 'run' };
}
test('a blocked indicator read preserves only the credited frame until replacement', async () => {
	const { results, update } = await open();
	await expect.poll(() => results.frame?.item.result_set_id).toBe('a');
	const frame = results.frame;
	update(paused());

	await tick();
	expect(results.frame).toBe(frame);
	expect(results.refreshing).toBe(true);
	expect(results.paintedLabel).toBe('Index');
	update(workspace('b', 'available'));
	await expect.poll(() => results.stagedFrame?.rasterUrl).toBe('b.json');
	results.tilesReady('b.json');
	await expect.poll(() => results.frame?.city?.result_set_id).toBe('city-b');
});
test.each(['credits', 'withdrawal', 'access', 'project', 'generation', 'inactive', 'preparation'])(
	'a paused read cannot revive a frame after losing %s',
	async (reason) => {
		const { results, update } = await open(reason !== 'credits');
		await expect.poll(() => results.paintFrame?.rasterUrl).toBe('a.json');
		const w = paused();
		if (reason === 'withdrawal') w.indicator_reads_paused = false;
		if (reason === 'project') w.project_id = 'other';
		if (reason === 'generation') w.prepared_layers.generation = 'new';
		if (reason === 'inactive') w.active_workflow_id = null;
		if (reason === 'preparation') w.prepared_layers.status = 'updating';
		update(reason === 'access' ? undefined : w);
		await expect.poll(() => results.frame).toBeNull();
		update(paused());
		await tick();
		expect(results.frame).toBeNull();
	}
);

test('losing attribution during a lock drops the held result', async () => {
	const { results, update, client } = await open();
	await expect.poll(() => results.frame?.item.result_set_id).toBe('a');
	update(paused());
	await tick();
	expect(results.frame).not.toBeNull();
	await client
		.fetchQuery({
			queryKey: queryKeys.projectAttribution('project', 'p'),
			staleTime: 0,
			queryFn: async () => {
				throw new Error('credits denied');
			}
		})
		.catch(() => {});
	await expect.poll(() => results.frame, { timeout: 800 }).toBeNull();
});
