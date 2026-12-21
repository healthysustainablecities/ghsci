import { expect, test } from 'vitest';
import { isCovered, nextShown, topSurface, type SurfaceLayer } from './surfaces';

const layer = (id: string, more: Partial<SurfaceLayer> = {}): SurfaceLayer => ({
	id,
	surface: true,
	visible: true,
	z_index: 0,
	...more
});

test('the surface switched on last is the one drawn', () => {
	const population = layer('population', { z_index: 20, shownAt: nextShown() });
	const ndvi = layer('ndvi_year', { z_index: 12, shownAt: nextShown() });
	expect(topSurface([population, ndvi])).toBe('ndvi_year');
	population.shownAt = nextShown();
	expect(topSurface([population, ndvi])).toBe('population');
});

test('saved choices fall back to the registry’s order', () => {
	expect(
		topSurface([layer('ndvi_year', { z_index: 12 }), layer('population', { z_index: 20 })])
	).toBe('population');
});

test('a hidden surface, a line or no surface is never the top', () => {
	const streets = layer('network', { surface: false, z_index: 40, shownAt: nextShown() });
	expect(topSurface([streets, layer('ndvi_year', { visible: false })])).toBeNull();
	expect(topSurface([streets, layer('ndvi_year')])).toBe('ndvi_year');
});

test('a surface is covered by a later surface or by a result', () => {
	const population = layer('population', { z_index: 20 });
	const ndvi = layer('ndvi_year', { z_index: 12, shownAt: nextShown() });
	const streets = layer('network', { surface: false });
	const all = [population, ndvi, streets];
	expect(isCovered(population, all, false)).toBe(true);
	expect(isCovered(ndvi, all, false)).toBe(false);
	expect(isCovered(ndvi, all, true)).toBe(true);
	// lines are never covered, nor is a layer that is off
	expect(isCovered(streets, all, true)).toBe(false);
	expect(isCovered(layer('heat_ndbi', { visible: false }), all, true)).toBe(false);
});
