import { describe, expect, it } from 'vitest';
import { LEGACY_VALUES, pctDelta } from './legacy';

describe('pctDelta', () => {
	it('computes percent difference', () => {
		expect(pctDelta(110, 100)).toBeCloseTo(10);
		expect(pctDelta(95, 100)).toBeCloseTo(-5);
	});
	it('returns null when legacy is zero', () => {
		expect(pctDelta(5, 0)).toBeNull();
	});
});

describe('LEGACY_VALUES', () => {
	it('holds the official Las Palmas region reference values', () => {
		expect(LEGACY_VALUES.pop_per_sqkm).toBe(5261);
		expect(LEGACY_VALUES.pop_pct_access_500m_pt_any_score).toBe(92.074126);
	});
});
