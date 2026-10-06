import { describe, expect, it } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { layersSeedKey, seedAnalysisLayers } from './layersController.svelte';
import { paintedValues } from './resultsController.svelte';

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

	it('re-seeds the layers when a recompute republishes a tile archive under the same generation', () => {
		const prepared = (url: string | null) =>
			({
				generation: 'g1',
				items: [{ ...layer('grid_cell'), pmtiles_url: url }, layer('region')]
			}) as Parameters<typeof layersSeedKey>[1];
		const first = layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'));

		expect(layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'))).toBe(first);
		expect(layersSeedKey('p', prepared('/a.pmtiles?v=g1&r=bbbbbbbbbbbb'))).not.toBe(first);
		expect(layersSeedKey('p', prepared(null))).not.toBe(first);
		expect(layersSeedKey('q', prepared('/a.pmtiles?v=g1&r=aaaaaaaaaaaa'))).not.toBe(first);
		expect(layersSeedKey('p', undefined)).toBe('p::');
	});

	it('classifies exactly the finite values painted above the empty floor', () => {
		expect(
			Array.from(paintedValues(new Float64Array([Number.NaN, -1, 0.5, 1, 4, Infinity]), 1))
		).toEqual([1, 4]);
		expect(Array.from(paintedValues([0, 0.5, 1], null))).toEqual([0, 0.5, 1]);
	});
});
