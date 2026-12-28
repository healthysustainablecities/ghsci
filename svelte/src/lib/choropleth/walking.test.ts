import { expect, test } from 'vitest';
import { scaleColours } from '#lib/colours/index.js';
import { legendClasses } from './legend';
import {
	exactDistance,
	foldClasses,
	kilometres,
	kilometresText,
	walkingBars,
	walkingScale,
	walkingText,
	walkReading
} from './walking';

test('the limits stop at the search distance and the last class is open', () => {
	const scale = walkingScale(2000);
	expect(scale.breaks).toEqual([250, 500, 1000, 1500, 2000]);
	expect(scale.colors).toEqual(scaleColours('access', 6, true));
	const classes = legendClasses(scale, null);
	expect(classes.at(-1)).toMatchObject({ low: 2000, open: 'above' });
	// A walk starts at a real 0.
	expect(classes[0]).toMatchObject({ low: 0, high: 250 });
	expect(classes[0].open).toBeUndefined();
	expect(walkingScale(3000).breaks).toEqual(scale.breaks);
});

test('a colour keeps its meaning when the search is short', () => {
	const short = walkingScale(1000);
	expect(short.breaks).toEqual([250, 500, 1000]);
	expect(short.colors).toHaveLength(4);
	expect(short.colors.slice(0, 3)).toEqual(scaleColours('access', 6, true).slice(0, 3));
	expect(short.colors.at(-1)).toBe(scaleColours('access', 6, true).at(-1));
});

test('every class limit is a bar limit, so the bars fold into the classes', () => {
	const bars = walkingBars(2000);
	expect(bars).toHaveLength(16);
	expect(walkingBars(3000)).toEqual(bars);
	expect(walkingBars(700)).toEqual([125, 250, 375, 500, 625, 700]);
	for (const horizon of [500, 700, 1000, 2000, 3000])
		expect(walkingBars(horizon)).toEqual(expect.arrayContaining(walkingScale(horizon).breaks));
	const cells = Array.from({ length: 17 }, (_, i) => i + 1);
	const { breaks } = walkingScale(2000);
	const folded = foldClasses({ breaks: bars, cells, population: cells }, breaks)!;
	expect(folded).toEqual({
		breaks,
		cells: [3, 7, 26, 42, 58, 17],
		population: [3, 7, 26, 42, 58, 17]
	});
	expect(foldClasses({ breaks: bars, cells, population: null }, breaks)?.population).toBeNull();
	expect(foldClasses({ breaks: [100], cells: [1, 2], population: null }, [250])).toBeNull();
});

test('distances are written in kilometres on the scale and as a reader says them elsewhere', () => {
	expect([250, 1500, 2000].map(kilometres)).toEqual(['0.25', '1.5', '2']);
	expect([250, 2000].map(kilometresText)).toEqual(['0.25 km', '2 km']);
	expect([350, 347.6, 999.7, 1449].map(walkingText)).toEqual(['350 m', '348 m', '1 km', '1.4 km']);
	expect([700, 1250, 2000].map(exactDistance)).toEqual(['700 m', '1.25 km', '2 km']);
});

test('a walk past the search reads as more than it', () => {
	const read = walkReading(1250);
	expect([350, 1249, 1251, Infinity].map(read)).toEqual([
		'350 m',
		'1.2 km',
		'More than 1.25 km',
		'More than 1.25 km'
	]);
});
