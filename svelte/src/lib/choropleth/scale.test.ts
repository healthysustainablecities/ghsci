import { describe, expect, it } from 'vitest';
import { choroplethScale, colorForValue, sampleRamp } from './scale';

const RAMP = ['#000', '#222', '#444', '#666', '#888', '#aaa', '#fff'];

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
