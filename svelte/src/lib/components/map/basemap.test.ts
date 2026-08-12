import { describe, expect, it } from 'vitest';
import { defaultBasemapStyleFor, OPENFREEMAP_STYLES } from './basemap';

describe('defaultBasemapStyleFor', () => {
	it('pairs each app theme with a matching basemap', () => {
		// The helper indexes OPENFREEMAP_STYLES positionally, so this also guards
		// against a reorder silently opening every map on the wrong canvas.
		expect(defaultBasemapStyleFor('dark').id).toBe('dark');
		expect(defaultBasemapStyleFor('light').id).toBe('positron');
	});

	it('exposes unique switchable OpenFreeMap styles', () => {
		expect(OPENFREEMAP_STYLES.length).toBe(5);
		expect(new Set(OPENFREEMAP_STYLES.map((style) => style.id)).size).toBe(
			OPENFREEMAP_STYLES.length
		);
		for (const style of OPENFREEMAP_STYLES) {
			expect(style.url).toBe(`https://tiles.openfreemap.org/styles/${style.id}`);
		}
	});
});
