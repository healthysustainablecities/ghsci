import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { seedAnalysisLayers } from '#lib/analysis/layersController.svelte.js';
import { loadLayerVisibility, saveLayerVisibility } from './exploreLayerVisibility';

describe('exploreLayerVisibility', () => {
	beforeEach(() => localStorage.clear());
	afterEach(() => localStorage.clear());

	it('returns {} when nothing is stored', () => {
		expect(loadLayerVisibility('proj-a')).toEqual({});
	});

	it('isolates visibility per project (no cross-project bleed)', () => {
		saveLayerVisibility('proj-a', { population: true });
		saveLayerVisibility('proj-b', { population: false, network: true });
		// Saving B must not clobber A.
		expect(loadLayerVisibility('proj-a')).toEqual({ population: true });
		expect(loadLayerVisibility('proj-b')).toEqual({ population: false, network: true });
	});

	it('replaces a project map on re-save', () => {
		saveLayerVisibility('proj-a', { population: true, poi: true });
		saveLayerVisibility('proj-a', { population: false });
		expect(loadLayerVisibility('proj-a')).toEqual({ population: false });
	});

	it('unknown saved ids fall back to defaults', () => {
		saveLayerVisibility('proj-a', { grid_cell: false, landsat_hot_season: true, network: true });
		const entries = ['region', 'population', 'network', 'heat_lst'].map(
			(id) => ({ id, type_slug: id }) as LayerManifestEntry
		);
		const seeded = seedAnalysisLayers(entries, loadLayerVisibility('proj-a'));
		// As with nothing saved, but for the one id that is still a layer.
		expect(seeded).toEqual(seedAnalysisLayers(entries, { network: true }));
	});

	it('is a no-op / empty for a blank project id', () => {
		saveLayerVisibility('', { population: true });
		expect(loadLayerVisibility('')).toEqual({});
	});
});
