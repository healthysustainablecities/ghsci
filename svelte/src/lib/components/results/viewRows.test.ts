import { describe, expect, it } from 'vitest';
import { sortRows, viewRows, type ViewRow } from './viewRows';

const square = (x0: number, y0: number, x1: number, y1: number) => ({
	type: 'Polygon' as const,
	coordinates: [
		[
			[x0, y0],
			[x1, y0],
			[x1, y1],
			[x0, y1],
			[x0, y0]
		]
	]
});

describe('viewRows', () => {
	it('is one row per cell, its parts across tile edges joined, centred on the whole', () => {
		const rows = viewRows(
			[
				{ id: 'a', properties: { v: 10, population_total: 100 }, geometry: square(0, 0, 1, 2) },
				{ id: 'a', properties: { v: 10, population_total: 100 }, geometry: square(1, 0, 2, 2) },
				{ id: 'b', properties: { v: 30 }, geometry: square(4, 4, 6, 6) }
			],
			'v',
			{ hideBelow: null, people: true }
		);
		expect(rows).toEqual([
			{ id: 'a', value: 10, population: 100, centre: [1, 1] },
			{ id: 'b', value: 30, population: null, centre: [5, 5] }
		]);
	});

	it('leaves out what the map does not paint: no value, or under the floor', () => {
		const rows = viewRows(
			[
				{ id: 'a', properties: { v: null }, geometry: square(0, 0, 1, 1) },
				{ id: 'b', properties: { v: 0.5 }, geometry: square(0, 0, 1, 1) },
				{ id: 'c', properties: { v: 2 }, geometry: square(0, 0, 1, 1) }
			],
			'v',
			{ hideBelow: 1, people: true }
		);
		expect(rows.map((row) => row.id)).toEqual(['c']);
	});

	it('reports no people for overview areas: their figure is an average, not a count', () => {
		const [row] = viewRows(
			[{ id: 'a', properties: { v: 1, population_total: 50 }, geometry: square(0, 0, 1, 1) }],
			'v',
			{ hideBelow: null, people: false }
		);
		expect(row.population).toBeNull();
	});
});

describe('sortRows', () => {
	const rows: ViewRow[] = [
		{ id: 'a', value: 20, population: 300, centre: [0, 0] },
		{ id: 'b', value: 40, population: null, centre: [0, 0] },
		{ id: 'c', value: 10, population: 100, centre: [0, 0] }
	];

	it('orders by a column either way, rows without a figure last', () => {
		expect(sortRows(rows, 'value', 'descending').map((row) => row.id)).toEqual(['b', 'a', 'c']);
		expect(sortRows(rows, 'value', 'ascending').map((row) => row.id)).toEqual(['c', 'a', 'b']);
		expect(sortRows(rows, 'population', 'descending').map((row) => row.id)).toEqual([
			'a',
			'c',
			'b'
		]);
		expect(sortRows(rows, 'population', 'ascending').map((row) => row.id)).toEqual(['c', 'a', 'b']);
	});
});
