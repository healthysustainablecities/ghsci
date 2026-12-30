import { describe, expect, it } from 'vitest';
import { legendClasses, legendLimits, legendRule } from './legend';
import { classedScale, fixedScaleFor, yesNoScale } from './fixedScales';
import { choroplethScale, type ChoroplethScale } from './scale';
import { formatHeadline, formatNumber } from '#lib/utils.js';

const SCALE: ChoroplethScale = { breaks: [20, 40], colors: ['a', 'b', 'c'], min: 0, max: 100 };
const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];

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

describe('legendRule', () => {
	const five = (method: 'equal' | 'quantile', values: number[], whole = false) =>
		legendRule(choroplethScale(values, { method, classes: 5 }, RAMP, undefined, whole));
	const spread = Array.from({ length: 100 }, (_, i) => i + 1);

	it('gives the step of equal classes, and none where the steps differ', () => {
		expect(five('equal', [0, 1])).toEqual({ method: 'equal', step: 0.2 });
		// Whole numbers move each break up to the next one: 2, 3, 5, 6 of 0 to 7.
		expect(five('equal', [0, 7], true)).toBeNull();
		expect(five('equal', [3, 3])).toBeNull();
	});

	it('says nothing of classes that are one whole value each', () => {
		// The heat classes, 1 to 5, and the Overview's count of daily needs, 0 to 3.
		const heat = classedScale([], fixedScaleFor(null, [0.5, 5.5]), () => RAMP);
		const needs = classedScale(
			[],
			{
				domain: [-0.5, 3.5],
				classification: { method: 'equal', classes: 4 },
				ends: { whole: true }
			},
			() => RAMP.slice(1)
		);
		expect([legendRule(heat), legendRule(needs)]).toEqual([null, null]);
		// A step of 1 between values that are not whole numbers is still said.
		expect(five('equal', [0, 5])).toEqual({ method: 'equal', step: 1 });
	});

	it('claims equal counts only where the classes hold them', () => {
		expect(five('quantile', spread)).toEqual({ method: 'quantile' });
		// The zeros get a class of their own, larger than the others.
		expect(five('quantile', [...Array(50).fill(0), ...spread])).toBeNull();
		// Ties leave fewer classes.
		expect(five('quantile', [...spread, ...Array(100).fill(100)])).toBeNull();
		// Ties that leave every break, in the middle and at the top.
		const seventy = spread.slice(0, 70);
		expect(five('quantile', [...seventy, ...Array(30).fill(35)])).toBeNull();
		expect(five('quantile', [...seventy, ...Array(30).fill(60.5)])).toBeNull();
		// Whole numbers that do fill the classes alike.
		expect(five('quantile', spread, true)).toEqual({ method: 'quantile' });
	});
});

describe('the limits of a quantile scale', () => {
	const scale = (values: number[]) =>
		choroplethScale(values, { method: 'quantile', classes: 2 }, RAMP);

	it('are written with two decimals at most', () => {
		expect(legendLimits(scale([0, 0.0988, 1]), String).map((one) => one.text)).toEqual([
			'0',
			'0.1',
			'1'
		]);
	});

	it('keep their decimals where two would write two of them alike', () => {
		expect(legendLimits(scale([0.101, 0.104, 0.5]), String).map((one) => one.text)).toEqual([
			'0.101',
			'0.104',
			'0.5'
		]);
	});
});

describe('limits that would read alike', () => {
	const texts = (scale: ChoroplethScale, format: (value: number) => string) =>
		legendLimits(scale, format).map((one) => one.text);
	const scale = (min: number, stop: number, max: number): ChoroplethScale => ({
		breaks: [stop],
		colors: ['a', 'b'],
		min,
		max,
		method: 'equal'
	});

	it('are written with more digits', () => {
		expect(texts(scale(1234, 1236, 5000), formatHeadline)).toEqual(['1,234', '1,236', '5,000']);
	});

	it('write nothing but zero as zero', () => {
		const coarse = (value: number) => formatNumber(value, { maximumFractionDigits: 1 });
		expect(texts(scale(0.004, 0.5, 1), coarse)).toEqual(['0.004', '0.5', '1']);
		expect(texts(scale(-0.004, 0.5, 1), coarse)).toEqual(['-0.004', '0.5', '1']);
	});
});

describe('yesNoScale', () => {
	const scale = yesNoScale(() => RAMP, {});

	it('is two classes in the first and last colour of the ramp, with no rule line', () => {
		expect(scale.colors).toEqual([RAMP[0], RAMP[4]]);
		expect(scale.breaks).toEqual([50]);
		expect(legendRule(scale)).toBeNull();
	});

	it('keeps both classes of a map where every square is no', () => {
		const rows = legendClasses(scale, { breaks: [50], cells: [7, 0], population: [90, 0] });
		expect(rows.map((row) => [row.color, row.cells, row.share])).toEqual([
			[RAMP[0], 7, 1],
			[RAMP[4], 0, 0]
		]);
	});
});
