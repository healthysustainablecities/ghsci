import { describe, expect, it } from 'vitest';

import { isAggregateAtZoom } from './aggregateZoom';

describe('isAggregateAtZoom', () => {
	it('gates only below the native zoom', () => {
		expect(isAggregateAtZoom(12, 8)).toBe(true);
		expect(isAggregateAtZoom(12, 11.99)).toBe(true);
		expect(isAggregateAtZoom(12, 12)).toBe(false);
		expect(isAggregateAtZoom(12, 14)).toBe(false);
	});

	it('never gates layers without a pyramid', () => {
		expect(isAggregateAtZoom(null, 3)).toBe(false);
		expect(isAggregateAtZoom(undefined, 3)).toBe(false);
		expect(isAggregateAtZoom(12, null)).toBe(false);
	});
});
