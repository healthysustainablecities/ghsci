import { describe, expect, it } from 'vitest';
import {
	AOI_BUFFER_FILTER,
	AOI_COLOR,
	AOI_REGION_FILTER,
	BUFFER_PROP,
	aoiBounds,
	aoiBufferLinePaint,
	aoiRegionLinePaint
} from './aoi';

// A region collection: a small real boundary + a larger buffer halo (the halo
// carries `buffered_from`). Polygons so a single ring exercises the coord walk.
const REGION_FC: GeoJSON.FeatureCollection = {
	type: 'FeatureCollection',
	features: [
		{
			type: 'Feature',
			properties: {},
			geometry: {
				type: 'Polygon',
				coordinates: [
					[
						[0, 0],
						[2, 0],
						[2, 2],
						[0, 2],
						[0, 0]
					]
				]
			}
		},
		{
			type: 'Feature',
			properties: { [BUFFER_PROP]: 'project_region' },
			geometry: {
				type: 'Polygon',
				coordinates: [
					[
						[-1, -1],
						[3, -1],
						[3, 3],
						[-1, 3],
						[-1, -1]
					]
				]
			}
		}
	]
};

describe('AOI filters split the region collection by buffered_from', () => {
	it('region filter keeps only the real boundary (no buffered_from)', () => {
		expect(AOI_REGION_FILTER).toEqual(['!', ['has', BUFFER_PROP]]);
	});
	it('buffer filter keeps only the halo (has buffered_from)', () => {
		expect(AOI_BUFFER_FILTER).toEqual(['has', BUFFER_PROP]);
	});
});

describe('AOI line paint', () => {
	it('region line is the canonical AOI colour, solid (no dash)', () => {
		const paint = aoiRegionLinePaint(true);
		// linePaint wraps colour in a feature-state hover `case`; base is AOI_COLOR.
		expect(JSON.stringify(paint['line-color'])).toContain(AOI_COLOR);
		expect(paint).not.toHaveProperty('line-dasharray');
	});

	it('buffer line is the same hue, dashed, and lighter', () => {
		const paint = aoiBufferLinePaint(true);
		expect(paint['line-color']).toBe(AOI_COLOR);
		expect(paint['line-dasharray']).toEqual([2, 2]);
		expect(paint['line-opacity']).toBeLessThan(1);
	});

	it('respects the zoom-scaling toggle (flat width when off)', () => {
		expect(aoiBufferLinePaint(false)['line-width']).toBe(1.5);
		expect(Array.isArray(aoiBufferLinePaint(true)['line-width'])).toBe(true);
	});
});

describe('aoiBounds frames what the AOI depicts', () => {
	it('unbuffered: bounds of the real boundary only', () => {
		expect(aoiBounds(REGION_FC, false)).toEqual([0, 0, 2, 2]);
	});

	it('buffered: bounds include the halo', () => {
		expect(aoiBounds(REGION_FC, true)).toEqual([-1, -1, 3, 3]);
	});

	it('returns null before the region geometry loads', () => {
		expect(aoiBounds(null, false)).toBeNull();
		expect(aoiBounds(undefined, true)).toBeNull();
	});
});
