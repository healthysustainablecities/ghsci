import { describe, expect, it } from 'vitest';
import { MAP_DEFAULTS } from './mapDefaults';
import { defaultBasemapStyleFor } from './basemap';

// The one test that names the values: every other test reads MAP_DEFAULTS.
describe('MAP_DEFAULTS', () => {
	it('opens a map on its 3D buildings, with the surface at 75%', () => {
		expect(MAP_DEFAULTS.view).toBe('buildings');
		expect(MAP_DEFAULTS.surfaceOpacity).toBe(0.75);
	});

	it('names the basemap of each theme', () => {
		expect(defaultBasemapStyleFor('light').id).toBe(MAP_DEFAULTS.basemap.light);
		expect(defaultBasemapStyleFor('dark').id).toBe(MAP_DEFAULTS.basemap.dark);
	});
});
