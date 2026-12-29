import { describe, expect, it } from 'vitest';
import { legendClasses, legendLimits } from './legend';
import { fixedScaleFor } from './fixedScales';
import { choroplethScale, type ChoroplethScale } from './scale';

const SCALE: ChoroplethScale = { breaks: [20, 40], colors: ['a', 'b', 'c'], min: 0, max: 100 };

describe('legendClasses', () => {
	it('is one row per class, low to high, each spanning its breaks', () => {
		expect(legendClasses(SCALE, null)).toEqual([
			{ color: 'a', low: 0, high: 20, cells: null, squares: null, share: null },
			{ color: 'b', low: 20, high: 40, cells: null, squares: null, share: null },
			{ color: 'c', low: 40, high: 100, cells: null, squares: null, share: null }
		]);
	});

	it('takes each class its cells and its shares of the squares and of the people', () => {
		const rows = legendClasses(SCALE, {
			breaks: [20, 40],
			cells: [1, 0, 3],
			population: [50, 0, 150]
		});
		expect(rows.map((row) => [row.cells, row.squares, row.share])).toEqual([
			[1, 0.25, 0.25],
			[0, 0, 0],
			[3, 0.75, 0.75]
		]);
	});

	it('starts a whole scale from just under zero at 0, not at minus zero', () => {
		const whole = { breaks: [0.5], colors: ['a', 'b'], min: -0.5, max: 1.5, whole: true };
		expect(Object.is(legendClasses(whole, null)[0].low, 0)).toBe(true);
	});

	it('has no shares without people to share', () => {
		const counted = { breaks: [20, 40], cells: [1, 0, 3] };
		expect(legendClasses(SCALE, { ...counted, population: null }).map((r) => r.share)).toEqual([
			null,
			null,
			null
		]);
		expect(legendClasses(SCALE, { ...counted, population: [0, 0, 0] }).map((r) => r.share)).toEqual(
			[null, null, null]
		);
		expect(legendClasses(SCALE, { ...counted, population: null })[2].cells).toBe(3);
	});

	it('ignores counts made for other breaks: they describe another classification', () => {
		const stale = { breaks: [10, 40], cells: [1, 0, 3], population: [1, 1, 1] };
		expect(legendClasses(SCALE, stale).every((row) => row.cells === null)).toBe(true);
	});

	it('on whole numbers a class ends at the last value it holds', () => {
		const counts = { breaks: [2, 3, 4], colors: ['a', 'b', 'c', 'd'], min: 1, max: 5, whole: true };
		expect(legendClasses(counts, null).map((row) => [row.low, row.high])).toEqual([
			[1, 1],
			[2, 2],
			[3, 3],
			[4, 5]
		]);
	});

	it('names the classes of a one-to-five score by the value each holds', () => {
		// A city without a class 5 included: the limits are the score's, not the city's.
		const { domain, classification, ends } = fixedScaleFor(null, [0.5, 5.5])!;
		const scale = { ...choroplethScale([1, 2, 4], classification, [...'abcde'], domain), ...ends };
		expect(legendClasses(scale, null).map((row) => [row.low, row.high])).toEqual(
			[1, 2, 3, 4, 5].map((n) => [n, n])
		);
	});

	it('leaves the ends open where values can pass the limits', () => {
		const rows = legendClasses({ ...SCALE, open: 'both' }, null);
		expect(rows.map(({ low, high, open }) => [low, high, open])).toEqual([
			[0, 20, 'below'],
			[20, 40, undefined],
			[40, 100, 'above']
		]);
	});

	it('a scale with one class is one row over its whole range', () => {
		const single: ChoroplethScale = { breaks: [], colors: ['z'], min: 5, max: 5 };
		expect(legendClasses(single, { breaks: [], cells: [9], population: [90] })).toEqual([
			{ color: 'z', low: 5, high: 5, cells: 9, squares: 1, share: 1 }
		]);
	});
});

describe('legendLimits', () => {
	const limits = (scale: ChoroplethScale) => legendLimits(scale, String);
	const texts = (scale: ChoroplethScale) => limits(scale).map(({ text }) => text);
	const classes = (count: number, limit: (index: number) => number): ChoroplethScale => ({
		breaks: Array.from({ length: count - 1 }, (_, i) => limit(i + 1)),
		colors: Array.from({ length: count }, (_, i) => String(i)),
		min: limit(0),
		max: limit(count)
	});

	it('writes each limit under its joint, and both ends', () => {
		expect(limits(SCALE)).toEqual([
			{ at: 0, text: '0' },
			{ at: 1, text: '20' },
			{ at: 2, text: '40' },
			{ at: 3, text: '100' }
		]);
	});

	it('writes an open end as what lies past its limit', () => {
		expect(texts({ ...SCALE, open: 'above' })).toEqual(['0', '20', '40', '>40']);
		// Both open: each end names the joint beside it.
		expect(texts({ ...SCALE, open: 'both' })).toEqual(['<20', '>40']);
	});

	it('leaves out a limit that touches the one before it, or the end', () => {
		expect(texts(classes(5, (i) => i * 20))).toEqual(['0', '20', '40', '60', '80', '100']);
		expect(texts(classes(10, (i) => i * 10))).toEqual([
			'0',
			'10',
			'20',
			'30',
			'40',
			'50',
			'60',
			'70',
			'80',
			'100'
		]);
		const people = ['12', '1.2k', '4.6k', '8.9k', '14.5k', '38.1k'];
		expect(
			legendLimits(
				classes(5, (i) => i),
				(i) => people[i]
			)
		).toEqual([
			{ at: 0, text: '12' },
			{ at: 1, text: '1.2k' },
			{ at: 2, text: '4.6k' },
			{ at: 3, text: '8.9k' },
			{ at: 5, text: '38.1k' }
		]);
		// Next to one left out there is room again.
		expect(texts(classes(5, (i) => 1000000 + i))).toEqual(['1000000', '1000002', '1000005']);
	});

	it('names a class of whole numbers in its middle, and a map of one value once', () => {
		const whole = { breaks: [1.5, 2.5], colors: ['a', 'b', 'c'], min: 0.5, max: 4.5, whole: true };
		expect(limits(whole)).toEqual([
			{ at: 0.5, text: '1' },
			{ at: 1.5, text: '2' },
			{ at: 2.5, text: '3–4' }
		]);
		expect(limits({ breaks: [], colors: ['z'], min: 5, max: 5 })).toEqual([{ at: 0.5, text: '5' }]);
	});
});
