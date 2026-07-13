import { describe, expect, it } from 'vitest';
import { LEGACY_VALUES, legacyColumn, pctDelta } from './legacy';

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
	it('holds the gpkg Las Palmas region reference values (5000 m indicators_region)', () => {
		expect(LEGACY_VALUES.pop_per_sqkm).toBe(5219);
		expect(LEGACY_VALUES.pop_pct_access_500m_pt_any_score).toBe(92.10754392637456);
	});
	it('includes the newly added region covariates', () => {
		expect(LEGACY_VALUES.region_area_sqkm).toBe(62.98789962184057);
		expect(LEGACY_VALUES.region_population).toBe(328711);
	});
});

describe('legacyColumn', () => {
	it('returns the display label for slugs legacy renamed', () => {
		expect(legacyColumn('region_area_sqkm')).toBe('Area (sqkm)');
		expect(legacyColumn('region_population')).toBe('Population estimate');
		expect(legacyColumn('intersection_count')).toBe('Intersections');
	});
	it('returns the slug verbatim for the columns that already match', () => {
		expect(legacyColumn('urban_sample_point_count')).toBe('urban_sample_point_count');
		expect(legacyColumn('pop_walkability')).toBe('pop_walkability');
	});
});
