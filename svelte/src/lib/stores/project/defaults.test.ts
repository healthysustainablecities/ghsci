import { describe, expect, it } from 'vitest';

import {
	DEFAULT_METHODOLOGY,
	canonicalGrid,
	defaultProjectDraft,
	restoreDefaultSettings
} from './defaults';
import { populationIsUpload } from './population';
import type { ProjectDraftConfig } from './types';

type PopSource = ProjectDraftConfig['sources']['population'];
const src = (preset: string | null, params: Record<string, unknown>): PopSource => ({
	loader: 'population',
	preset,
	params
});

const CUSTOM_GRID = { method: 'hex', size: 500 } as unknown as ProjectDraftConfig['aggregation'];

function customised(population: PopSource): ProjectDraftConfig {
	const cfg = defaultProjectDraft();
	cfg.sources.population = population;
	cfg.aggregation = CUSTOM_GRID;
	cfg.methodology = 'custom' as unknown as ProjectDraftConfig['methodology'];
	return cfg;
}

describe('populationIsUpload', () => {
	it.each([
		['a stored file', src(null, { source_path: '/data/pop.tif' }), true],
		['a stored file under an upload preset', src('upload', { source_path: 'a.tif' }), true],
		['an upload preset with no file yet', src('upload', {}), false],
		['a blank path', src('upload', { source_path: '   ' }), false],
		['a fetch with no file', src('ghsl', { fetch: { provider: 'ghsl' } }), false],
		[
			'a fetch alongside a path',
			src('ghsl', { source_path: 'a.tif', fetch: { provider: 'ghsl' } }),
			true
		],
		['an empty source', src(null, {}), false]
	])('%s', (_name, source, expected) => {
		expect(populationIsUpload(source)).toBe(expected);
	});
});

describe('restoreDefaultSettings and the population raster', () => {
	it('keeps the grid and method of a project whose population is an upload', () => {
		const cfg = customised(src(null, { source_path: '/data/pop.tif' }));
		const methodology = cfg.methodology;
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toBe(CUSTOM_GRID);
		expect(cfg.methodology).toBe(methodology);
	});

	it('keeps the grid and method of a stored file that sits alongside a fetch', () => {
		const cfg = customised(src('ghsl', { source_path: 'a.tif', fetch: { provider: 'ghsl' } }));
		const methodology = cfg.methodology;
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toBe(CUSTOM_GRID);
		expect(cfg.methodology).toBe(methodology);
	});

	it('still resets the other options of an upload project', () => {
		const cfg = customised(src(null, { source_path: '/data/pop.tif' }));
		cfg.population = {};
		restoreDefaultSettings(cfg);
		expect(cfg.population).toBeUndefined();
	});

	it('moves a fetched-preset project to the defaults', () => {
		const cfg = customised(src('ghsl', { fetch: { provider: 'ghsl' } }));
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual(canonicalGrid());
		expect(cfg.methodology).toBe(DEFAULT_METHODOLOGY);
	});

	it('moves an upload preset with no file yet to the defaults', () => {
		const cfg = customised(src('upload', {}));
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual(canonicalGrid());
		expect(cfg.methodology).toBe(DEFAULT_METHODOLOGY);
	});
});
