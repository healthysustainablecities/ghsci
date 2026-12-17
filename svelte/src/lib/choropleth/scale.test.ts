import { describe, expect, it } from 'vitest';
import { choroplethScale, sampleRamp } from './scale';
import { emptyBelowFor, fixedScaleFor, isCount } from './fixedScales';

const RAMP = ['#000', '#222', '#444', '#666', '#888', '#aaa', '#fff'];

/** Turin's `pct_access_500m_pt_osm_any_score` at grid-cell grain, post
 *  complete-AOI-grid: 21,998 cells, every cell scored, strictly binary under
 *  the default scoring — 15,300 at exactly 100 and 6,698 at exactly 0 (the
 *  explicit zeroes include unreachable and beyond-threshold cells). This is
 *  the distribution that painted the whole city one colour under quantile-7,
 *  and that crowds one class under the fixed ruler. */
const TURIN_TRANSIT = [...Array(15300).fill(100), ...Array(6698).fill(0)];

describe('choroplethScale — the one canonical builder', () => {
	it('classes drive the class (colour) count: 5 vs 7', () => {
		const v = Array.from({ length: 100 }, (_, i) => i + 1);
		const five = choroplethScale(v, { method: 'quantile', classes: 5 }, RAMP);
		const seven = choroplethScale(v, { method: 'quantile', classes: 7 }, RAMP);
		expect(five.colors.length).toBe(5); // breaks.length + 1
		expect(five.breaks.length).toBe(4);
		expect(seven.colors.length).toBe(7);
		expect(seven.breaks.length).toBe(6);
	});

	it('maps breaks to exactly one more colour than breaks', () => {
		const s = choroplethScale(
			[0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
			{ method: 'equal', classes: 5 },
			RAMP
		);
		expect(s.colors.length).toBe(s.breaks.length + 1);
		expect(s.min).toBe(0);
		expect(s.max).toBe(9);
	});

	it('a constant metric → single class (the ramp high colour)', () => {
		const s = choroplethScale([5, 5, 5], { method: 'quantile', classes: 7 }, RAMP);
		expect(s.breaks).toEqual([]);
		expect(s.colors).toEqual([RAMP[RAMP.length - 1]]);
	});

	it('empty input → degenerate single-colour scale', () => {
		const s = choroplethScale([], { method: 'natural', classes: 7 }, RAMP);
		expect(s.colors).toHaveLength(1);
		expect(s.breaks).toEqual([]);
	});
});

describe('fixed domain — one ruler per unit, not one per city', () => {
	const PCT = fixedScaleFor('percent_0_100')!;

	it('percent_0_100 rules 0–100 in five equal classes', () => {
		expect(PCT.domain).toEqual([0, 100]);
		expect(PCT.classification).toEqual({ method: 'equal', classes: 5 });
	});

	it('score_0_100 (per-cell access scores) shares the same ruler', () => {
		const score = fixedScaleFor('score_0_100')!;
		expect(score.domain).toEqual([0, 100]);
		expect(score.classification).toEqual({ method: 'equal', classes: 5 });
	});

	it('m (walking distance) rules 0–1500 in five equal classes, strongest colour on the shortest', () => {
		const metres = fixedScaleFor('m')!;
		expect(metres.domain).toEqual([0, 1500]);
		expect(metres.classification).toEqual({ method: 'equal', classes: 6 });
		const ramp = ['a', 'b', 'c', 'd', 'e', 'f'];
		const scale = choroplethScale([], metres.classification, ramp, metres.domain, false, true);
		expect(scale.colors).toEqual(['f', 'e', 'd', 'c', 'b', 'a']);
		// 500 m, the threshold the city share is measured at, sits on a class break.
		expect(scale.breaks).toEqual([250, 500, 750, 1000, 1250]);
		expect(scale.reversed).toBe(true);
	});

	it('other units (and none) classify from their data, as before', () => {
		expect(fixedScaleFor('people_per_km2')).toBeNull();
		expect(fixedScaleFor(null)).toBeNull();
		expect(fixedScaleFor(undefined)).toBeNull();
	});

	it('two cities with different spreads get IDENTICAL breaks', () => {
		// The whole point. Turin is saturated; the second city is not. Same ruler.
		const other = [0, 5, 12, 30, 44, 58, 61, 77, 90];
		const a = choroplethScale(TURIN_TRANSIT, PCT.classification, RAMP, PCT.domain);
		const b = choroplethScale(other, PCT.classification, RAMP, PCT.domain);
		expect(a.breaks).toEqual([20, 40, 60, 80]);
		expect(b.breaks).toEqual(a.breaks);
		expect([b.min, b.max]).toEqual([0, 100]);
	});

	it('without the domain, the same data keeps two classes, but on its own ruler', () => {
		// Quantile-7 breaks all land on 100: one class of the top value, over the rest.
		const own = choroplethScale(TURIN_TRANSIT, { method: 'quantile', classes: 7 }, RAMP);
		expect(own.breaks).toEqual([100]);

		// With the fixed domain the zero-access cells separate from the saturated ones:
		// 0 sits below the first break, 100 above the last.
		const fixed = choroplethScale(TURIN_TRANSIT, PCT.classification, RAMP, PCT.domain);
		expect(fixed.breaks).toEqual([20, 40, 60, 80]);
	});

	it('a fixed domain survives an empty value array (no degenerate 0–0 legend)', () => {
		const s = choroplethScale([], PCT.classification, RAMP, PCT.domain);
		expect(s.breaks).toEqual([20, 40, 60, 80]);
		expect([s.min, s.max]).toEqual([0, 100]);
	});
});

describe('whole numbers', () => {
	// The bar counts of the cells that hold one, as the 101-point summary gives them.
	const bars = [...Array.from({ length: 80 }, () => 1), ...Array.from({ length: 15 }, () => 2)];
	const counts = [...bars, 3, 3, 3.4, 4, 4.6, 5];

	it('breaks on whole numbers, so no class falls between two values', () => {
		const scale = choroplethScale(
			counts,
			{ method: 'quantile', classes: 7 },
			RAMP,
			undefined,
			true
		);
		expect(scale.breaks.every(Number.isInteger)).toBe(true);
		expect(scale.breaks).toEqual([...new Set(scale.breaks)]);
		expect(scale.colors).toHaveLength(scale.breaks.length + 1);
	});

	it('leaves other scales where the data puts them', () => {
		const scale = choroplethScale(counts, { method: 'equal', classes: 5 }, RAMP);
		expect(scale.breaks).toHaveLength(4);
		expect(scale.breaks[0]).toBeCloseTo(1.8);
	});

	it('a count of one value is a single class', () => {
		const scale = choroplethScale(
			[1, 1, 1],
			{ method: 'quantile', classes: 7 },
			RAMP,
			undefined,
			true
		);
		expect(scale).toMatchObject({ breaks: [], min: 1, max: 1 });
	});
});

describe('isCount', () => {
	it('is the count unit only', () => {
		expect(isCount('count')).toBe(true);
		expect(isCount('percent_0_100')).toBe(false);
		expect(isCount(null)).toBe(false);
	});
});

describe('emptyBelowFor', () => {
	it('hides the cells of a count that hold nothing, and of the density map', () => {
		expect(emptyBelowFor({ slug: 'grid_intersection_count', unit: 'count' })).toBe(1);
		expect(emptyBelowFor({ slug: 'population_per_sqkm', unit: 'people_per_km2' })).toBe(1);
	});

	it('paints every other metric, and nothing selected', () => {
		expect(emptyBelowFor({ slug: 'pct_access_500m_cafe_score', unit: 'score_0_100' })).toBeNull();
		expect(emptyBelowFor(null)).toBeNull();
	});
});

describe('sampleRamp', () => {
	it('returns n colours for n ≤ ramp length, keeping the ends', () => {
		const s = sampleRamp(RAMP, 3);
		expect(s).toHaveLength(3);
		expect(s[0]).toBe(RAMP[0]);
		expect(s.at(-1)).toBe(RAMP.at(-1));
	});
	it('returns the whole ramp when n ≥ ramp length', () => {
		expect(sampleRamp(RAMP, 20)).toEqual(RAMP);
	});
});
