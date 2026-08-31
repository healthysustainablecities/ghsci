import { describe, expect, it } from 'vitest';
import { choroplethScale, classCounts, colorForValue, sampleRamp, scaleNote } from './scale';
import { fixedScaleFor } from './fixedScales';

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

	it('without the domain, the same data collapses to one class — the reported bug', () => {
		// Quantile-7 breaks all land on 100, `dedupeBreaks` drops them, every cell
		// paints the ramp's high colour — including the 764 with zero access.
		const collapsed = choroplethScale(TURIN_TRANSIT, { method: 'quantile', classes: 7 }, RAMP);
		expect(collapsed.breaks).toEqual([]);
		expect(colorForValue(collapsed, 0)).toBe(colorForValue(collapsed, 100));

		// With the fixed domain the zero-access cells separate from the saturated ones.
		const fixed = choroplethScale(TURIN_TRANSIT, PCT.classification, RAMP, PCT.domain);
		expect(colorForValue(fixed, 0)).not.toBe(colorForValue(fixed, 100));
	});

	it('a fixed domain survives an empty value array (no degenerate 0–0 legend)', () => {
		const s = choroplethScale([], PCT.classification, RAMP, PCT.domain);
		expect(s.breaks).toEqual([20, 40, 60, 80]);
		expect([s.min, s.max]).toEqual([0, 100]);
	});
});

describe('scaleNote — the legend says when it cannot separate the data', () => {
	const PCT = fixedScaleFor('percent_0_100')!;

	it('reports the crowd when one class swallows the map', () => {
		const s = choroplethScale(TURIN_TRANSIT, PCT.classification, RAMP, PCT.domain);
		expect(classCounts(s, TURIN_TRANSIT).reduce((a, b) => a + b, 0)).toBe(TURIN_TRANSIT.length);
		// The top class is everything ≥ 80: the 15,300 saturated cells —
		// 15,300 of 21,998 = 70%, and only 2 of the 5 classes are populated.
		expect(scaleNote(s, TURIN_TRANSIT, PCT.classification.classes)).toBe(
			'2 of 5 classes in use — 70% of cells in one class'
		);
	});

	it('reports collapsed classes, so a one-colour map is never silent', () => {
		const s = choroplethScale(TURIN_TRANSIT, { method: 'quantile', classes: 7 }, RAMP);
		expect(scaleNote(s, TURIN_TRANSIT, 7)).toBe(
			'1 of 7 classes in use — 100% of cells in one class'
		);
	});

	it('stays quiet when the classes actually separate', () => {
		const spread = Array.from({ length: 100 }, (_, i) => i + 1);
		const s = choroplethScale(spread, { method: 'quantile', classes: 5 }, RAMP);
		expect(scaleNote(s, spread, 5)).toBeNull();
	});

	it('no values → no note (nothing to describe)', () => {
		const s = choroplethScale([], PCT.classification, RAMP, PCT.domain);
		expect(scaleNote(s, [], 5)).toBeNull();
	});
});

describe('colorForValue mirrors the MapLibre step (shared by map + legend + chart)', () => {
	const scale = { breaks: [150, 250], colors: ['lo', 'mid', 'hi'], min: 100, max: 300 };

	it('value < first break → first colour', () => {
		expect(colorForValue(scale, 149.9)).toBe('lo');
	});
	it('value on a break → upper class (left-closed step)', () => {
		expect(colorForValue(scale, 150)).toBe('mid');
		expect(colorForValue(scale, 250)).toBe('hi');
	});
	it('value ≥ last break → last colour', () => {
		expect(colorForValue(scale, 9999)).toBe('hi');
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
