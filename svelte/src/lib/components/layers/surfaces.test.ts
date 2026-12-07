import { expect, test } from 'vitest';
import { coveredBy, nextShown, topSurface, type SurfaceLayer } from './surfaces';

const layer = (type_slug: string, more: Partial<SurfaceLayer> = {}): SurfaceLayer => ({
	type_slug,
	surface: true,
	visible: true,
	z_index: 0,
	...more
});

test('the surface switched on last is the one drawn', () => {
	const population = layer('grid_cell', { z_index: 20, shownAt: nextShown() });
	const ndvi = layer('ndvi_year', { z_index: 12, shownAt: nextShown() });
	expect(topSurface([population, ndvi])).toBe('ndvi_year');
	population.shownAt = nextShown();
	expect(topSurface([population, ndvi])).toBe('grid_cell');
});

test('saved choices fall back to the registry’s order', () => {
	expect(
		topSurface([layer('ndvi_year', { z_index: 12 }), layer('grid_cell', { z_index: 20 })])
	).toBe('grid_cell');
});

test('a hidden surface, a line or no surface is never the top', () => {
	const streets = layer('network', { surface: false, z_index: 40, shownAt: nextShown() });
	expect(topSurface([streets, layer('ndvi_year', { visible: false })])).toBeNull();
	expect(topSurface([streets, layer('ndvi_year')])).toBe('ndvi_year');
});

test('a covered surface says what covers it', () => {
	const population = layer('grid_cell', { z_index: 20 });
	const ndvi = layer('ndvi_year', { z_index: 12, shownAt: nextShown() });
	const streets = layer('network', { surface: false });
	const all = [population, ndvi, streets];
	expect(coveredBy(population, all, null)).toEqual({ slug: 'ndvi_year' });
	expect(coveredBy(ndvi, all, null)).toBeNull();
	// lines are never covered, and a layer that is off has nothing to say
	expect(coveredBy(streets, all, 'Walkability')).toBeNull();
	expect(coveredBy(layer('s2_hot_season', { visible: false }), all, null)).toBeNull();
	// a result drawn over the inputs is what shows in place of every surface, the
	// one under another surface included: the note names what the reader sees
	expect(coveredBy(ndvi, all, 'Walkability')).toEqual({ name: 'Walkability' });
	expect(coveredBy(population, all, 'Walkability')).toEqual({ name: 'Walkability' });
});
