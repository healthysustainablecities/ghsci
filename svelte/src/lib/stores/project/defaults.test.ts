import { describe, expect, it } from 'vitest';

import { applyGrid, defaultProjectDraft } from './defaults';
import { populationIsUpload } from './population';
import type { ProjectDraftConfig } from './types';

type PopSource = ProjectDraftConfig['sources']['population'];
const src = (preset: string | null, params: Record<string, unknown>): PopSource => ({
	loader: 'population',
	preset,
	params
});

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
