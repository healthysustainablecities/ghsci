import { describe, expect, it } from 'vitest';
import shared from '../../../../tests/fixtures/class_breaks.json';
import { classify, dedupeBreaks, DEFAULT_CLASSIFICATION, type ClassMethod } from './classification';

const SEQ = Array.from({ length: 100 }, (_, i) => i + 1); // 1..100

describe('dedupeBreaks — isolated, swappable break post-processing', () => {
	it('de-duplicates, keeps a break at max, drops the rest outside, and sorts ascending', () => {
		// raw with dups (2), boundary hits (0 == min, 10 == max), out-of-range (-1, 11),
		// and out-of-order (7 before 3).
		expect(dedupeBreaks([2, 2, 0, 10, -1, 11, 7, 3], 0, 10)).toEqual([2, 3, 7, 10]);
	});

	it('a degenerate (all-equal) raw set collapses to no interior breaks', () => {
		expect(dedupeBreaks([5, 5, 5], 0, 10)).toEqual([5]);
		expect(dedupeBreaks([0, 0, 0], 0, 10)).toEqual([]); // all == min → dropped
	});
});

describe('classify — common invariants across methods', () => {
	const methods: ClassMethod[] = ['quantile', 'equal', 'natural'];
	for (const method of methods) {
		it(`${method}: yields classes-1 strictly-increasing interior breaks`, () => {
			const breaks = classify(SEQ, { method, classes: 7 });
			expect(breaks.length).toBe(6); // classes - 1
			for (let i = 1; i < breaks.length; i++) {
				expect(breaks[i]).toBeGreaterThan(breaks[i - 1]);
			}
			// Strictly inside (min, max) so the MapLibre `step` stops are valid.
			expect(breaks[0]).toBeGreaterThan(1);
			expect(breaks.at(-1)!).toBeLessThan(100);
			expect(classify(SEQ, { method, classes: 5 }).length).toBe(4);
		});

		it(`${method}: a constant metric or no values at all is a single class`, () => {
			expect(classify([5, 5, 5, 5], { method, classes: 7 })).toEqual([]);
			expect(classify([], { method, classes: 7 })).toEqual([]);
		});

		it(`${method}: drops non-finite values`, () => {
			const breaks = classify([NaN, 1, Infinity, 50, 100], { method, classes: 3 });
			expect(breaks.every((b) => b > 1 && b <= 100)).toBe(true);
		});
	}
});

describe('classify — a quantile scale over a heavy floor', () => {
	// A sparse count: 94 % of cells hold none, the rest 1 to 9 (Las Palmas restaurants).
	const sparse = [
		...Array(940).fill(0),
		...Array(40).fill(1),
		...Array(12).fill(2),
		3,
		4,
		5,
		6,
		7,
		8,
		9,
		9
	];

	it('gives the floor a class of its own and splits the rest by count', () => {
		const breaks = classify(sparse, { method: 'quantile', classes: 7 });
		// It used to be [] (one class, "0–9"): every equal-count break sat on 0.
		expect(breaks[0]).toBe(1);
		expect(breaks.length).toBeGreaterThan(1);
		for (let i = 1; i < breaks.length; i++) expect(breaks[i]).toBeGreaterThan(breaks[i - 1]);
		expect(breaks.at(-1)!).toBeLessThan(9);
	});

	it('leaves a floor below one class share as it was', () => {
		const light = [...Array(10).fill(0), ...SEQ];
		const values = [...light].sort((a, b) => a - b);
		const n = values.length;
		const expected = [1, 2, 3, 4, 5, 6].map((k) => {
			const h = (n - 1) * (k / 7);
			const lo = Math.floor(h);
			return values[lo] + (h - lo) * (values[lo + 1] - values[lo]);
		});
		expect(classify(light, { method: 'quantile', classes: 7 })).toEqual(expected);
	});
});

describe('classify — a top value that holds a class of its own', () => {
	// Five food courts in 13,447 cells: 0s, and a 1 at the very top of the summary.
	const presence = [...Array.from({ length: 100 }, () => 0), 1];

	it.each(['quantile', 'natural'] as const)('%s keeps the class of the top value', (method) => {
		expect(classify(presence, { method, classes: 7 })).toEqual([1]);
	});
});

describe('classify — breaks in float noise', () => {
	it('merges breaks that only separate the noise around one value', () => {
		// Intersections per km² over cells of nearly 0.01 km²: 0, ~100 and ~200, and 800.
		const noisy = [99.998, 99.999, 100, 100.001, 199.999, 200.001];
		expect(dedupeBreaks(noisy, 0, 800)).toEqual([99.998, 199.999]);
	});

	it('keeps the low breaks of a skewed metric, close as they are next to its range', () => {
		expect(dedupeBreaks([0.1, 1, 5, 30], 0, 100000)).toEqual([0.1, 1, 5, 30]);
	});
});

describe('classify — method-specific behaviour', () => {
	it('equal-interval places breaks at even widths', () => {
		// 0..100, 5 classes → breaks at 20,40,60,80.
		const breaks = classify([0, 100], { method: 'equal', classes: 5 });
		expect(breaks).toEqual([20, 40, 60, 80]);
	});

	it('quantile follows the data mass; equal-interval follows the range', () => {
		// One high outlier: the quantile break sits among the dense low values,
		// while the equal-interval break sits at the mid-range (~500).
		const skew = [1, 2, 3, 4, 5, 6, 7, 8, 9, 1000];
		const [q] = classify(skew, { method: 'quantile', classes: 2 });
		const [e] = classify(skew, { method: 'equal', classes: 2 });
		expect(q).toBeLessThan(e);
		expect(e).toBeGreaterThan(100);
	});

	it('natural (ckmeans) break is the lower edge of the next cluster', () => {
		// Two tight clusters {1,2,3} and {100,101,102} → one break at 100.
		const breaks = classify([1, 2, 3, 100, 101, 102], { method: 'natural', classes: 2 });
		expect(breaks).toEqual([100]);
	});

	it('natural clamps k to the distinct-value count (never throws)', () => {
		// Only 3 distinct values but 7 classes requested.
		const breaks = classify([1, 1, 2, 2, 3, 3], { method: 'natural', classes: 7 });
		expect(breaks.length).toBeLessThanOrEqual(2);
		for (let i = 1; i < breaks.length; i++) expect(breaks[i]).toBeGreaterThan(breaks[i - 1]);
	});
});

// `tests/unit/test_report_classes.py` holds the PDF report to the same file.
describe('the classes shared with the PDF report', () => {
	it.each(shared)('$name', ({ values, quantile, equal }) => {
		expect(classify(values, DEFAULT_CLASSIFICATION)).toEqual(quantile);
		expect(classify(values, { method: 'equal', classes: 5 })).toEqual(equal);
	});
});

it('merges values equal to about 6 significant digits, and no others', () => {
	const equal = { method: 'equal', classes: 2 } as const;
	expect(classify([30.447429656982422, 30.44742774963379], equal)).toEqual([]);
	expect(classify([1, 1.0001], equal)).toHaveLength(1);
});
