import { describe, expect, it, vi } from 'vitest';
import { bboxKey, fitMapToBbox, isValidBbox } from './mapCamera';

describe('mapCamera', () => {
	it('validates finite, non-empty bounding boxes', () => {
		expect(isValidBbox([1, 2, 3, 4])).toBe(true);
		expect(isValidBbox([1, 2, 1, 4])).toBe(false);
		expect(isValidBbox([1, 2, 3, Infinity])).toBe(false);
		expect(isValidBbox(null)).toBe(false);
	});

	it('builds stable scoped keys with normalized precision', () => {
		expect(bboxKey([1, 2, 3.1234567, 4], 'project-a')).toBe(
			'project-a:1.000000,2.000000,3.123457,4.000000'
		);
		expect(bboxKey([1, 2, 1, 4], 'project-a')).toBeNull();
	});

	it('fits valid bounds with shared defaults and overrides, at the bearing the map has', () => {
		const fitBounds = vi.fn();
		const fitted = fitMapToBbox({ fitBounds, getBearing: () => -17 } as never, [1, 2, 3, 4], {
			maxZoom: 12,
			duration: 250
		});

		expect(fitted).toBe(true);
		expect(fitBounds).toHaveBeenCalledWith(
			[
				[1, 2],
				[3, 4]
			],
			{ padding: 40, maxZoom: 12, animate: false, bearing: -17, duration: 250 }
		);
	});

	it('does not fit invalid bounds', () => {
		const fitBounds = vi.fn();

		expect(fitMapToBbox({ fitBounds } as never, [1, 2, 1, 4])).toBe(false);
		expect(fitBounds).not.toHaveBeenCalled();
	});
});
