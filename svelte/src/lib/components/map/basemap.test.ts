import { describe, expect, it } from 'vitest';
import { BASEMAP_STYLE_URL, OPENFREEMAP_STYLES } from './basemap';

describe('BASEMAP_STYLE_URL', () => {
	it('is an OpenFreeMap hosted style URL (key-free vector tiles)', () => {
		expect(BASEMAP_STYLE_URL).toMatch(/^https:\/\/tiles\.openfreemap\.org\/styles\/\w+$/);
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
