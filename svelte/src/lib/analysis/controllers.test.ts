import { describe, expect, it } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { topSurface } from '#lib/components/layers/surfaces.js';
import { layersSeedKey, seedAnalysisLayers } from './layersController.svelte';
import type { WorkflowState } from '#lib/api/workflow.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';
import {
	failedIndicators,
	indicatorMarks,
	latestIndicatorRun,
	staleIndicators
} from './indicatorMarks';

const layer = (type_slug: string): LayerManifestEntry =>
	({ type_slug, name: type_slug }) as LayerManifestEntry;

describe('analysis controllers', () => {
	it('uses saved visibility and otherwise shows only the region by default', () => {
		expect(
			seedAnalysisLayers([layer('region'), layer('population'), layer('network')], {
				network: true
			})
		).toMatchObject([
			{ type_slug: 'region', visible: true },
			{ type_slug: 'population', visible: false },
			{ type_slug: 'network', visible: true }
		]);
	});

	it('keeps the surface that was on top across a reload or a new generation', () => {
		const surface = (type_slug: string, z_index: number) =>
			({ ...layer(type_slug), surface: true, z_index }) as LayerManifestEntry;
		const entries = [surface('ndvi_year', 12), surface('grid_cell', 20)];
		const saved = { ndvi_year: true, grid_cell: true };
		// with nothing remembered, the registry's order decides: Population
		expect(topSurface(seedAnalysisLayers(entries, saved))).toBe('grid_cell');
		expect(topSurface(seedAnalysisLayers(entries, saved, 'ndvi_year'))).toBe('ndvi_year');
		// twice over: a later seed does not lose it
		expect(topSurface(seedAnalysisLayers(entries, saved, 'ndvi_year'))).toBe('ndvi_year');
	});

	it('re-seeds the layers when a file they draw from appears or changes under the same generation', () => {
		const prepared = (url: string | null, raster: string | null = null) =>
			({
				generation: 'g1',
				items: [
					{ ...layer('open_space'), pmtiles_url: url },
					{ ...layer('grid_cell'), raster_url: raster },
					layer('region')
				]
			}) as Parameters<typeof layersSeedKey>[1];
		const first = layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'));

		expect(layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'))).toBe(first);
		expect(layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=bbbbbbbbbbbb'))).not.toBe(first);
		expect(layersSeedKey('p', prepared(null))).not.toBe(first);
		expect(layersSeedKey('q', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'))).not.toBe(first);
		// A value raster written after the manifest was first read.
		expect(
			layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa', '/rasters/k.json'))
		).not.toBe(first);
		expect(layersSeedKey('p', undefined)).toBe('p::');
	});
});

describe('per-indicator state', () => {
	const phase = (phase_key: string, status: string, tasks: unknown[] = [], in_run = true) => ({
		id: `p-${phase_key}`,
		phase_key,
		position: 0,
		status,
		steps_total: 0,
		steps_done: 0,
		warning_count: 0,
		in_run,
		freshness: 'current',
		tasks
	});
	const task = (node_ref: string, status: string, task_kind = 'indicator_compute') => ({
		id: node_ref,
		task_key: node_ref,
		task_kind,
		node_ref,
		required: false,
		status,
		current_attempt_number: 1
	});
	const run = (id: string, phases: ReturnType<typeof phase>[]) =>
		({
			workflow_run_id: id,
			status: 'succeeded',
			scope: 'required',
			target_phase: 'x',
			phases
		}) as WorkflowState;

	it('stale: will_update indicator nodes, without their prefix', () => {
		const analysis = {
			indicators: {
				affected: [
					{ node: 'indicator:walk', kind: 'indicator', status: 'will_update', reason_codes: [] },
					{ node: 'indicator:food', kind: 'indicator', status: 'will_check', reason_codes: [] },
					{ node: 'loader:osm', kind: 'loader', status: 'will_update', reason_codes: [] }
				]
			}
		} as unknown as Parameters<typeof staleIndicators>[0];
		expect([...staleIndicators(analysis)]).toEqual(['walk']);
		expect(staleIndicators(undefined).size).toBe(0);
	});

	it('failed: the failed indicator steps of a run', () => {
		const detail = run('w1', [
			phase('data_preparation', 'succeeded', [task('osm', 'failed', 'loader')]),
			phase('indicator_computation', 'succeeded', [task('a', 'failed'), task('b', 'succeeded')])
		]);
		expect([...failedIndicators(detail)]).toEqual(['a']);
	});

	it('a later data-only run does not hide the failed indicators (Review Focus 4)', () => {
		const dataOnly = run('w2', [
			phase('data_preparation', 'succeeded'),
			phase('indicator_computation', 'not_started', [], false)
		]);
		const withFailure = run('w1', [
			phase('data_preparation', 'succeeded'),
			phase('indicator_computation', 'succeeded')
		]);
		expect(latestIndicatorRun([dataOnly, withFailure])?.workflow_run_id).toBe('w1');
		// Still computing: not settled, so not the run the dots come from.
		const going = run('w3', [phase('indicator_computation', 'running')]);
		expect(latestIndicatorRun([going, withFailure])?.workflow_run_id).toBe('w1');
		expect(latestIndicatorRun(null)).toBeNull();
	});

	it('marks match the key, the painted slug or the whole-city slug; failed wins', () => {
		const metric = (key: string, slug: string, regionSlug: string | null) =>
			({ key, paint: { item: { slug } }, regionSlug }) as unknown as PickableMetric;
		const metrics = [
			metric('k1', 'grid_1', null),
			metric('k2', 'grid_2', 'pop_2'),
			metric('k3', 'grid_3', 'pop_3'),
			metric('k4', 'grid_4', null)
		];
		const marks = indicatorMarks(
			metrics,
			new Set(['k1', 'pop_2', 'grid_3']),
			new Set(['grid_3', 'zzz'])
		);
		expect(Object.fromEntries(marks)).toEqual({ k1: 'stale', k2: 'stale', k3: 'failed' });
	});
});
