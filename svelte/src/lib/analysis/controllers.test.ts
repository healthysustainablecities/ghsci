import { describe, expect, it } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { topSurface } from '#lib/components/layers/surfaces.js';
import { layersSeedKey, seedAnalysisLayers } from './layersController.svelte';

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
