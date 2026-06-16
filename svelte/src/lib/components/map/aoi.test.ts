import { describe, expect, it } from 'vitest';
import {
	AOI_BUFFER_FILTER,
	AOI_COLOR,
	AOI_REGION_FILTER,
	BUFFER_PROP,
	aoiBufferLinePaint,
	aoiRegionLinePaint
} from './aoi';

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
