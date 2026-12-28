import { describe, expect, it } from 'vitest';
import { areaCsv, areaMeasures, areaRows, areaScale, areaTally } from './areaModel';
import type { AreaSummary } from '#lib/api/areaSummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';

const feature = (id: string, name: string, properties: Record<string, number>) => ({
	type: 'Feature',
	id,
	geometry: { type: 'Point', coordinates: [0, 0] },
	properties: { name, analysed_share: 1, ...properties }
});

const SHARE = 'area_pop_pct_access_500m_fresh_food_market_score';
const INDEX = 'area_pop_walkability';
const WALKABILITY = 'area_pop_all_cities_walkability';

const summary = (features: ReturnType<typeof feature>[]): AreaSummary => ({
	type: 'FeatureCollection',
	file_overlaps: false,
	adds_up_to_region: true,
	shortfall: null,
	areas_population: 100,
	region_population: 100,
	indicators: [
		{
			slug: 'area_population',
			name: 'Population',
			unit: 'people',
			copy_slug: null,
			region_slug: null
		},
		{
			slug: SHARE,
			name: 'Share',
			unit: 'percent_0_100',
			copy_slug: 'pop_pct_access_500m_fresh_food_market_score',
			region_slug: 'pop_pct_access_500m_fresh_food_market_score'
		},
		{
			slug: INDEX,
			name: 'Walkability',
			unit: 'index',
			copy_slug: 'pop_walkability',
			region_slug: 'pop_walkability'
		},
		{
			slug: 'area_intersection_count',
			name: 'Intersection count per custom area',
			unit: 'count',
			copy_slug: null,
			region_slug: null
		},
		{
			slug: WALKABILITY,
			name: 'Population-weighted walkability relative to 25 cities, per custom area',
			unit: 'z_score',
			copy_slug: 'all_cities_walkability',
			region_slug: null
		}
	],
	features
});

const metric = (label: string, slug: string, unit: string, grain = 'region') =>
	({
		key: slug,
		topic: 'walkability',
		label,
		grains: [{ grain, slug, unit_label: unit }]
	}) as unknown as PublishedMetric;

const CATALOG = [
	metric('Walkability', 'pop_walkability', 'relative score'),
	metric('Food market', 'pop_pct_access_500m_fresh_food_market_score', '% with access'),
	metric('City population', 'region_population', 'people'),
	metric(
		'Walkability relative to 25 cities',
		'all_cities_walkability',
		'relative score',
		'grid_cell'
	)
];

const ramp = (classes: number) => Array.from({ length: classes }, (_, i) => `#${i}`);

describe('areaMeasures', () => {
	it('offers the figures the server gives reader copy, in catalog order, with the city figure', () => {
		const measures = areaMeasures(summary([]), CATALOG, [
			{ slug: 'pop_pct_access_500m_fresh_food_market_score', value: 69.5 }
		]);

		expect(measures.map((m) => m.slug)).toEqual([INDEX, SHARE, WALKABILITY]);
		expect(measures.slice(0, 2).map((m) => m.label)).toEqual(['Walkability', 'Food market']);
		expect(measures[1]).toMatchObject({
			slug: SHARE,
			unit: 'percent_0_100',
			unitLabel: '% with access',
			cityValue: 69.5
		});
		expect(measures[0].cityValue).toBeNull();
	});

	it("reads a figure the report maps without a twin in the grid indicator's words, with no city figure", () => {
		const measures = areaMeasures(summary([]), CATALOG, [
			{ slug: 'all_cities_walkability', value: 0.3 }
		]);

		expect(measures.find((m) => m.slug === WALKABILITY)).toEqual({
			slug: WALKABILITY,
			key: 'all_cities_walkability',
			topic: 'walkability',
			label: 'Walkability relative to 25 cities',
			unit: 'z_score',
			unitLabel: 'relative score',
			cityValue: null
		});
	});
});

describe('areaRows', () => {
	const areas = summary([
		feature('a', 'Low', { [SHARE]: 10, area_population: 5 }),
		feature('b', 'Empty', {}),
		feature('c', 'High', { [SHARE]: 90, area_population: 7 })
	]);

	it('ranks by the measure, with areas that have no value last', () => {
		expect(areaRows(areas, SHARE).map((row) => row.name)).toEqual(['High', 'Low', 'Empty']);
	});

	it('keeps the file order without a measure', () => {
		expect(areaRows(areas, null).map((row) => row.name)).toEqual(['Low', 'Empty', 'High']);
	});
});

describe('areaScale', () => {
	const rows = (values: number[]) =>
		areaRows(summary(values.map((v, i) => feature(`${i}`, `${i}`, { [INDEX]: v }))), INDEX);

	it('keeps the fixed ruler for percentages, whatever the areas span', () => {
		const scale = areaScale(rows([71, 71.5, 72]), 'percent_0_100', ramp);

		expect(scale.breaks).toEqual([20, 40, 60, 80]);
		expect([scale.min, scale.max]).toEqual([0, 100]);
	});

	it('bands a close set evenly rather than by rank', () => {
		// Quantiles would give the outlier a class to itself and spread the rest.
		const scale = areaScale(rows([10, 10.1, 10.2, 10.3, 20]), 'index', ramp);

		expect(scale.breaks).toEqual([12, 14, 16, 18]);
		expect(scale.colors).toHaveLength(5);
	});

	it('keeps the limits a metric sets, so 0 stays the middle colour', () => {
		const scale = areaScale(rows([0.4, 1, 8]), 'z_score', ramp, [-6, 6]);

		expect(scale.breaks.map((b) => Math.round(b * 10) / 10)).toEqual([-3.6, -1.2, 1.2, 3.6]);
		expect(scale.open).toBe('both');
	});

	it('gives a single area a single class', () => {
		expect(areaScale(rows([3]), 'index', ramp).breaks).toEqual([]);
	});
});

describe('areaTally', () => {
	it('counts areas and people the way the map steps: a break opens the class above', () => {
		const rows = areaRows(
			summary([
				feature('a', 'a', { [SHARE]: 20, area_population: 100 }),
				feature('b', 'b', { [SHARE]: 19, area_population: 50 }),
				feature('c', 'c', { area_population: 900 })
			]),
			SHARE
		);
		const scale = areaScale(rows, 'percent_0_100', ramp);

		expect(areaTally(rows, scale)).toEqual({
			breaks: scale.breaks,
			cells: [1, 1, 0, 0, 0],
			population: [50, 100, 0, 0, 0]
		});
	});
});

describe('areaCsv', () => {
	it('keeps a name from the file from running as a spreadsheet formula', () => {
		const [, row] = areaCsv(summary([feature('a', '=HYPERLINK("x")', {})])).split('\n');

		expect(row.startsWith(`"'=HYPERLINK(""x"")",`)).toBe(true);
	});

	it('writes a row per area and a column per indicator, quoting where it must', () => {
		const csv = areaCsv(
			summary([
				feature('a', 'North, west', { area_population: 5, [SHARE]: 10 }),
				feature('b', 'East', { area_population: 6 })
			])
		);

		expect(csv).toBe(
			`name,analysed_share,area_population,${SHARE},${INDEX},area_intersection_count,${WALKABILITY}\n` +
				'"North, west",1,5,10,,,\n' +
				'East,1,6,,,,\n'
		);
	});
});
