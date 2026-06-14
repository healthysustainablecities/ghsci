import { describe, expect, it } from 'vitest';
import { BASEMAP_STYLE_URL } from './basemap';

describe('BASEMAP_STYLE_URL', () => {
	it('is an OpenFreeMap hosted style URL (key-free vector tiles)', () => {
		expect(BASEMAP_STYLE_URL).toMatch(/^https:\/\/tiles\.openfreemap\.org\/styles\/\w+$/);
	});
});
