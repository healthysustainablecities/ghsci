import { STUDY_AREA } from '#lib/colours/index.js';
import { describe, expect, it } from 'vitest';
import {
	AOI_BUFFER_FILTER,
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

import { STROKE_SHAPE, zoomWidth } from '#lib/components/layers/paint.js';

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
		const paint = aoiRegionLinePaint();
		// linePaint wraps colour in a feature-state hover `case`; base is STUDY_AREA.
		expect(JSON.stringify(paint['line-color'])).toContain(STUDY_AREA);
		expect(paint).not.toHaveProperty('line-dasharray');
	});

	// Regression: the region is offered a colour, width and opacity by the layer
	// panel's styling menu, and the paint used to ignore all three — the boundary stayed 2px sky-blue whatever was set.
	it('honours the resolved region style, so an override reaches the map', () => {
		const paint = aoiRegionLinePaint({ color: '#ff0000', size: 6, opacity: 0.4 });
		expect(paint['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 6));
		expect(JSON.stringify(paint['line-color'])).toContain('#ff0000');
		expect(JSON.stringify(paint['line-opacity'])).toContain('0.4');
	});

	// One row in the input-layer box toggles and styles the whole AOI, so an override
	// set there must land on BOTH lines — same colour, same width, same opacity.
	it('buffer follows the region style exactly, dash aside', () => {
		const style = { color: '#ff0000', size: 6, opacity: 0.4 };
		const { 'line-dasharray': dash, ...rest } = aoiBufferLinePaint(style);
		expect(dash).toEqual([2, 2]);
		expect(rest).toEqual(aoiRegionLinePaint(style));
		expect(rest['line-width']).toEqual(zoomWidth(STROKE_SHAPE, 6));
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
