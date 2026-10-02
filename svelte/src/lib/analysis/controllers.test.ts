import { describe, expect, it } from 'vitest';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { seedAnalysisLayers } from './layersController.svelte';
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

	it('classifies exactly the finite values painted above the empty floor', () => {
		expect(
			Array.from(paintedValues(new Float64Array([Number.NaN, -1, 0.5, 1, 4, Infinity]), 1))
		).toEqual([1, 4]);
		expect(Array.from(paintedValues([0, 0.5, 1], null))).toEqual([0, 0.5, 1]);
	});
});
