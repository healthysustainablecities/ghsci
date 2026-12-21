import { expect, test } from 'vitest';
import { distributionBars, distributionLimits } from './distribution';

const spread = (low: number, high: number) =>
	Array.from({ length: 101 }, (_, i) => low + ((high - low) * i) / 100);

test('the target is a limit, on equal round steps', () => {
	const limits = distributionLimits(spread(17, 18_400), null, 5700);
	expect(limits).toContain(5700);
	expect(limits[1] - limits[0]).toBe(1000);
	expect(limits.length).toBeLessThanOrEqual(23);
});

test('a target below every value is still a limit', () => {
	expect(distributionLimits(spread(110, 260), null, 100)[0]).toBe(100);
});

test('a target above every value is still a limit', () => {
	expect(distributionLimits(spread(500, 3000), null, 5700).at(-1)).toBe(5700);
});

test('no limit sits at or below the smallest value', () => {
	const limits = distributionLimits(spread(0, 3), null, null);
	expect(limits[0]).toBe(0.2);
	expect(limits.at(-1)).toBeLessThanOrEqual(3);
});

test('a fixed domain gives inner limits only', () => {
	expect(distributionLimits(spread(20, 60), [0, 100], null)).toEqual(
		Array.from({ length: 19 }, (_, i) => 5 * (i + 1))
	);
});

test('steps have no floating-point tails', () => {
	expect(distributionLimits(spread(0, 3), null, null)).toContain(0.6);
});

test('negative values keep round limits', () => {
	expect(distributionLimits(spread(-7, 5), null, null)).toContain(0);
});

test('one repeated value, or none, has no bars', () => {
	expect(distributionLimits(spread(4, 4), null, null)).toEqual([]);
	expect(distributionLimits([], null, 5700)).toEqual([]);
});

test('a few far-off squares do not leave the rest without an axis', () => {
	// 1st and 99th percentile equal: nothing to divide.
	const mostlyOne = [0, ...Array.from({ length: 99 }, () => 2), 9];
	expect(distributionLimits(mostlyOne, null, null)).toEqual([]);
});

const scale = { breaks: [10, 20], colors: ['a', 'b', 'c'], min: 0, max: 30 };

test('a bar takes its middle colour, an open bar the colour at its limit', () => {
	const bars = distributionBars(
		[5, 12, 25],
		{ breaks: [5, 12, 25], cells: [1, 1, 1, 1], population: [10, 20, 30, 40] },
		scale
	);
	expect(bars).toEqual([
		{ low: null, high: 5, color: 'a', share: 0.1 },
		{ low: 5, high: 12, color: 'a', share: 0.2 },
		{ low: 12, high: 25, color: 'b', share: 0.3 },
		{ low: 25, high: null, color: 'c', share: 0.4 }
	]);
});

test('no people: no bars; counts for other limits: not read yet', () => {
	const counts = { breaks: [5], cells: [1, 1], population: [0, 0] };
	expect(distributionBars([5], counts, scale)).toBeNull();
	expect(distributionBars([5], { ...counts, population: null }, scale)).toBeNull();
	expect(distributionBars([6], { ...counts, population: [1, 1] }, scale)).toBeUndefined();
});
