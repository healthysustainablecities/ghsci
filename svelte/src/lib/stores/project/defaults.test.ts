import { describe, expect, it } from 'vitest';

import {
	NEW_PROJECT_GRID,
	applyGrid,
	defaultProjectDraft,
	gridMethodology,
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

const LEGACY_FILTERS = {
	clip_to_grid_cells: true,
	exclude_open_space: true,
	origin_pop_threshold: { enabled: true, value: 1, on_missing: 'drop' }
};
const NO_FILTERS = {
	clip_to_grid_cells: false,
	exclude_open_space: false,
	origin_pop_threshold: { enabled: false, value: null, on_missing: 'keep' }
};

describe('applyGrid', () => {
	it('Standard brings every legacy setting, and Custom takes them back', () => {
		const cfg = defaultProjectDraft();
		cfg.sample_points!.interval_m = 20;
		applyGrid(cfg, 'legacy_grid');
		expect(cfg.aggregation).toEqual({ method: 'legacy_grid' });
		expect(cfg.methodology).toBe('legacy_v4_16');
		expect(cfg.sample_points).toMatchObject({ ...LEGACY_FILTERS, interval_m: 20 });

		applyGrid(cfg, 'canonical');
		expect(cfg.aggregation).toEqual({ method: 'canonical' });
		expect(cfg.methodology).toBe('legacy_v0');
		expect(cfg.sample_points).toMatchObject({ ...NO_FILTERS, interval_m: 20 });
	});

	it('gives a draft with no sample points section one', () => {
		const cfg = defaultProjectDraft();
		delete cfg.sample_points;
		applyGrid(cfg, 'legacy_grid');
		expect(cfg.sample_points).toMatchObject(LEGACY_FILTERS);
	});

	it('shares no object between projects', () => {
		const [one, other] = [defaultProjectDraft(), defaultProjectDraft()];
		applyGrid(one, 'legacy_grid');
		applyGrid(other, 'legacy_grid');
		one.sample_points!.origin_pop_threshold!.value = 5;
		expect(other.sample_points!.origin_pop_threshold!.value).toBe(1);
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

	it('still resets the other options of an upload project', () => {
		const cfg = customised(src(null, { source_path: '/data/pop.tif' }));
		cfg.population = {};
		restoreDefaultSettings(cfg);
		expect(cfg.population).toBeUndefined();
	});

	it('moves a fetched-preset project to the defaults', () => {
		const cfg = customised(src('ghsl', { fetch: { provider: 'ghsl' } }));
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual({ method: NEW_PROJECT_GRID });
		expect(cfg.methodology).toBe(gridMethodology(NEW_PROJECT_GRID));
	});

	it('gives an upload project the filters of the grid it keeps', () => {
		const cfg = defaultProjectDraft();
		cfg.sources.population = src(null, { source_path: '/data/pop.tif' });
		applyGrid(cfg, 'canonical');
		cfg.sample_points!.clip_to_grid_cells = true;
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual({ method: 'canonical' });
		expect(cfg.sample_points).toMatchObject(NO_FILTERS);
	});

	it('keeps an upload project’s method where it is not its grid’s', () => {
		const cfg = defaultProjectDraft();
		cfg.sources.population = src(null, { source_path: '/data/pop.tif' });
		cfg.aggregation = { method: 'legacy_grid' };
		cfg.methodology = 'legacy_v0';
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual({ method: 'legacy_grid' });
		expect(cfg.methodology).toBe('legacy_v0');
		expect(cfg.sample_points).toMatchObject(LEGACY_FILTERS);
	});

	// The backend refuses a key of another grid, and the settings page that removes
	// them may never be opened.
	it.each([
		{ method: 'canonical', active_grid_name: 'g1_mollweide_100m' },
		{ method: 'metric_regular', grid_size_m: 250 }
	] as const)('leaves no key of the $method grid behind', (aggregation) => {
		const cfg = defaultProjectDraft();
		cfg.aggregation = { ...aggregation };
		restoreDefaultSettings(cfg);
		expect(cfg.aggregation).toEqual({ method: NEW_PROJECT_GRID });
	});
});
