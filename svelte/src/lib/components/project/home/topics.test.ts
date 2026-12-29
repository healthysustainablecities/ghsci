import { expect, test } from 'vitest';
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import { legendClasses } from '#lib/choropleth/index.js';
import { scaleColours, scaleOfLayer, scaleOfMetric } from '#lib/colours/index.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { metricsOf } from '#lib/test/topics.js';
import { definitions, formatOf, heatPeriod, scaleFor, topicViews } from './topics.js';

const walkSlug = (key: string) => `pop_pct_access_500m_${key}_score`;
const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const FOOD = walkSlug('fresh_food_market');
const EVERY_20 = walkSlug('pt_gtfs_freq_20');
const COVER = 'green_cover_pct';
const NDVI = 'green_index';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
const NEEDS = 'pop_pct_all_daily_needs';
const INDEX = 'pop_walkability';
const ROWS = {
	access: [
		FOOD,
		walkSlug('convenience'),
		walkSlug('pt_any'),
		EVERY_20,
		walkSlug('public_open_space_any'),
		walkSlug('public_open_space_large'),
		...['restaurant', 'cafe', 'fast_food', 'bar', 'pub', 'food_court'].map(walkSlug)
	],
	walkability: [NEEDS, INDEX, DENSITY, CONNECTIVITY],
	green_space: [COVER, NDVI],
	urban_heat: [SURFACE, HEAT]
};
// Not in the page's order.
const ALL = Object.values(ROWS).flat().reverse();

const metric = (key: string, slug: string): ProjectMetric => ({ ...metricsOf([slug])[0], key });

type Over = {
	slugs?: string[];
	figures?: CityFigure[];
	metrics?: ProjectMetric[];
	window?: [string, string] | null;
	config?: Partial<ProjectDraftConfig>;
	outdated?: boolean;
};
const inputOf = (over: Over) => ({
	metrics: over.metrics ?? metricsOf(ALL),
	figures: over.figures ?? (over.slugs ?? ALL).map((slug) => ({ slug, value: 31.4 })),
	heatWindow: over.window === undefined ? ['2026-05-01', '2026-08-31'] : over.window,
	config: { ...defaultProjectDraft(), ...over.config },
	outdated: over.outdated ?? false
});
const views = (over: Over = {}) => topicViews(inputOf(over));
const notes = (over: Over = {}) =>
	definitions(inputOf(over), views(over))
		.join(' ')
		// `formatRange` spaces its dash with thin spaces.
		.replace(/\s/g, ' ');
const rowsOf = (over: Over = {}) =>
	Object.fromEntries(views(over).map(({ id, measures }) => [id, measures.map((m) => m.slug)]));
const measure = (slug: string, over: Over = {}) =>
	views(over)
		.flatMap(({ measures }) => measures)
		.find((one) => one.slug === slug)!;
const figure = (slug: string, value: number, walk?: CityFigure['walk']) => ({
	figures: [{ slug, value, walk }]
});

test('four topics and their measures, in the page’s order', () => {
	expect(rowsOf()).toEqual(ROWS);
	expect(views().map(({ title }) => title)).toEqual([
		'Access',
		'Walkability',
		'Vegetation',
		'Heat'
	]);
});

test('titles and headings are the catalogue’s words', () => {
	const renamed = metricsOf(ALL).map((one) => ({
		...one,
		topic_label: `${one.topic_label}!`,
		group_label: one.group_label && `${one.group_label}?`
	}));
	const [access, , , heat] = views({ metrics: renamed });
	expect([access.title, heat.title]).toEqual(['Access!', 'Heat!']);
	expect(access.measures[0].heading).toBe('Food shops?');
});

test('a topic holds only what has a result, and goes without any', () => {
	expect(rowsOf({ slugs: [SURFACE] })).toEqual({ urban_heat: [SURFACE] });
	expect(rowsOf({ slugs: [COVER] })).toEqual({ green_space: [COVER] });
});

test('a figure the catalogue does not publish has no row', () => {
	expect(rowsOf({ slugs: [FOOD, HEAT], metrics: metricsOf([FOOD]) })).toEqual({ access: [FOOD] });
});

test('only Access has headings', () => {
	const [access, ...others] = views();
	expect([...new Set(access.measures.map(({ heading }) => heading))]).toEqual([
		'Food shops',
		'Public transport',
		'Open space',
		'Eating out'
	]);
	for (const { heading } of others.flatMap(({ measures }) => measures)) expect(heading).toBeNull();
});

test('every map has a colour per class', () => {
	for (const { map } of views().flatMap(({ measures }) => measures)) {
		const { breaks, colors } = scaleFor(map, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])!;
		expect(colors).toHaveLength(breaks.length + 1);
	}
});

test('a walk: the share, the distance and the place, and its map', () => {
	const one = measure(FOOD, figure(FOOD, 56.35, { distances_m: [500] }));
	expect(one.text).toBe('56%');
	expect(one.residents).toBe(56.35);
	expect(one.statement).toBe('of residents live within a 500 m walk of a food market');
	expect(one.map).toMatchObject({
		source: { access: 'fresh_food_market' },
		title: 'Walking distance (km)'
	});
});

test('every walk waits for the classes that come with its raster', () => {
	for (const slug of ROWS.access) {
		const { map } = measure(slug, figure(slug, 60, { distances_m: [500] }));
		expect(scaleFor(map, undefined)).toBeNull();
	}
});

test('a walk scored with other distances says so', () => {
	const two = measure(FOOD, figure(FOOD, 60, { distances_m: [800, 400] }));
	expect(two.statement).toBe('of residents live within a 800 m or 400 m walk of a food market');
});

test('a share next to none or all is not rounded to it', () => {
	const text = (value: number) => measure(FOOD, figure(FOOD, value)).text;
	expect([0, 0.42, 2.15, 99.6, 100].map(text)).toEqual(['0%', '0.4%', '2%', '99.6%', '100%']);
});

test('vegetation and temperature are not shares of residents', () => {
	for (const slug of [COVER, SURFACE]) expect(measure(slug).residents).toBeNull();
	expect(measure(SURFACE).text).toBe('31.4 °C');
	expect(measure(SURFACE).map).toMatchObject({ source: { layer: 'heat_lst' } });
	expect(measure(HEAT).residents).toBe(31.4);
});

test('temperature is classed by the city’s own fifths, once its values are known', () => {
	const map = measure(SURFACE).map;
	expect(scaleFor(map, undefined)).toBeNull();
	const scale = scaleFor(map, [30, 32, 34, 36, 38, 40])!;
	expect(scale).toMatchObject({ breaks: [32, 34, 36, 38], min: 30, max: 40 });
	expect(formatOf(map, scale)(32)).toBe('32.0');
	// Equal fifths are one class, not several of no width, and no class is empty.
	// Nor is the noise of one value stored in 32 bits.
	for (const flatSample of [Array(5).fill(30), [30.447429656982422, 30.44742774963379]]) {
		const flat = scaleFor(map, flatSample)!;
		expect(flat.breaks).toEqual([]);
		expect(flat.colors).toHaveLength(1);
		expect(formatOf(map, flat)(flat.min)).toMatch(/^30/);
	}
	expect(scaleFor(map, [30, 30, 30, 30, 38])!.breaks).toEqual([38]);
});

test('shown but not computed: no row, and no topic without one', () => {
	const over = { slugs: [FOOD], metrics: [metric('heat', HEAT), metric('food', FOOD)] };
	expect(rowsOf(over)).toEqual({ access: [FOOD] });
	expect(measure(FOOD, over).metric).toBe('food');
});

test('large public green space is not on the page', () => {
	expect(views({ slugs: [walkSlug('large_public_green_space')] })).toEqual([]);
});

const override = (slug: string, params: Record<string, unknown>) => ({
	config: { indicators: { overrides: { [slug]: params }, display: {} } }
});

test('daily needs: the share, its walks, and a map of how many are nearby', () => {
	const at = (...distances_m: number[]) => measure(NEEDS, figure(NEEDS, 49, { distances_m }));
	expect(at(500)).toMatchObject({
		name: 'Daily needs nearby',
		text: '49%',
		residents: 49,
		statement: 'of residents have all three daily needs within a 500 m walk',
		note: 'A food market, a convenience store and a public transport stop'
	});
	expect(at(400, 800).statement).toBe(
		'of residents have all three daily needs within a 400 m or 800 m walk'
	);
	const { map } = at(500);
	expect(map).toMatchObject({
		source: { grid: 'local_daily_living' },
		title: 'Daily needs nearby, of 3'
	});
	const scale = scaleFor(map, undefined)!;
	expect(scale.breaks).toEqual([0.5, 1.5, 2.5]);
	expect(
		legendClasses(scale, null).map(({ low, high }) => [low, high].map(formatOf(map, scale)))
	).toEqual(['0', '1', '2', '3'].map((value) => [value, value]));
});

test('daily needs under the weighted mean: the map of the share itself', () => {
	const { map } = measure(NEEDS, override('sp_daily_living_score', { formula: 'weighted_mean' }));
	expect(map.source).toEqual({ grid: 'pct_all_daily_needs' });
	expect(scaleFor(map, undefined)!.breaks).toEqual([20, 40, 60, 80]);
});

test('the walkability index is a map without a figure', () => {
	expect(measure(INDEX)).toMatchObject({
		text: null,
		residents: null,
		statement: 'Blue areas are more walkable than the city’s average, brown areas less.',
		map: {
			source: { grid: 'local_walkability' },
			title: 'Walkability, 0 is the city’s average',
			scale: 'midpoint'
		}
	});
	// Against 25 cities it would be another map.
	const benchmark = override('sp_walkability_index', { reference: 'benchmark' });
	expect(rowsOf(benchmark).walkability).toEqual([NEEDS, DENSITY, CONNECTIVITY]);
});

test('of results that are out of date, the maps say nothing the settings decide', () => {
	// The setting can have changed since: the share and the direction hold either way.
	expect(measure(NEEDS, { outdated: true }).map.source).toEqual({ grid: 'pct_all_daily_needs' });
	expect(measure(INDEX, { outdated: true })).toMatchObject({
		statement: 'Blue areas are more walkable, brown areas less.',
		map: { source: { grid: 'local_walkability' }, title: 'Walkability index' }
	});
});

test('the vegetation index is not a share', () => {
	expect(measure(NDVI, figure(NDVI, 0.153))).toMatchObject({
		name: 'Vegetation index (NDVI)',
		text: '0.15',
		residents: null,
		statement: 'is the study area’s average vegetation index (NDVI) over the year',
		map: { source: { grid: 'grid_green_index' }, scale: 'vegetation', digits: 2 }
	});
});

test('green cover explains itself with the project’s own limit', () => {
	const at = (ndvi_threshold: number, outdated = false) =>
		measure(COVER, { config: { green_space: { ndvi_threshold } }, outdated }).note;
	expect(at(0.35)).toBe(
		'Land with a vegetation index (NDVI) of 0.35 or more, averaged over the year'
	);
	expect(at(0.35, true)).toBe('');
});

test('a hidden metric has no row, and a topic left empty goes', () => {
	const rows = rowsOf({
		metrics: [...metricsOf(ROWS.access), ...metricsOf(ROWS.walkability, 'hidden')]
	});
	expect(rows).not.toHaveProperty('walkability');
	expect(rows.access).toEqual(ROWS.access);
	// Nor when it was never computed.
	expect(rowsOf({ slugs: [], metrics: metricsOf([DENSITY], 'hidden') })).toEqual({});
});

test('the notes, word for word', () => {
	expect(notes()).toBe(
		'Shares weight 100 m grid squares by estimated residents. Average scheduled interval between departures, weekday timetable (GTFS), in the time window set for the project. Daily needs: a food market, a convenience store and a public transport stop, each within its walk. Density: 5,700+ residents per km² within a 1 km walk. Connectivity: 100+ intersections per km². Benchmarks associated with walking for transport (Lancet Global Health, 2022); not predictions. Green cover: share of valid Sentinel-2 pixels with annual mean vegetation index (NDVI) 0.2+. Vegetation index (NDVI): mean of valid Sentinel-2 pixels over the year. Surface temperature: Landsat 8, May 1 – August 31, 2026, averaged over grid squares weighted by residents. Not air temperature. Heat vulnerability index (Turner et al., 2025): exposure, sensitivity, adaptive capacity; class 5 of 5. Shares leave out residents of squares without a class.'
	);
	// Of what is measured only.
	expect(notes({ slugs: [FOOD] })).toBe('Shares weight 100 m grid squares by estimated residents.');
});

test('no heat period: its wording is left out', () => {
	const statement = (over: Over) => measure(SURFACE, over).statement.replace(/\s/g, ' ');
	expect(statement({ window: null })).toBe('mean surface temperature');
	expect(statement({})).toBe('mean surface temperature, May – August 2026');
	expect(notes({ window: null })).toContain(
		'Surface temperature: Landsat 8, averaged over grid squares'
	);
});

test('the heat period reads in days unless it is whole months', () => {
	const read = (window: [string, string] | null, whole: boolean) =>
		heatPeriod(window, whole)?.replace(/\s/g, ' ');
	expect(read(['2026-05-01', '2026-08-31'], true)).toBe('May – August 2026');
	expect(read(['2026-05-10', '2026-08-31'], true)).toBe('May 10 – August 31, 2026');
	expect(read(['2025-11-01', '2026-02-28'], true)).toBe('November 2025 – February 2026');
	expect(read(['2026-05-01', '2026-08-31'], false)).toBe('May 1 – August 31, 2026');
	expect(read(null, true)).toBeUndefined();
	expect(read(['', 'x'], true)).toBeUndefined();
});

test('a sentence that states a setting goes when the project sets it otherwise', () => {
	const near = override('sp_local_nh_avg_pop_density', { density_buffer_m: 800 });
	expect(notes(near)).not.toMatch(/1 km/);
	expect(measure(DENSITY, near).statement).not.toMatch(/1 km/);
	expect(measure(DENSITY).statement).toMatch(/1 km/);

	const dense = override('local_nh_population_density_meets_threshold', { threshold: 4000 });
	expect(measure(DENSITY, dense).statement).toBe(
		'of residents live in neighbourhoods that meet the density threshold set for the project'
	);
	expect(measure(DENSITY, dense).note).toBe('');
	expect(notes(dense)).not.toMatch(/5,700/);
	expect(notes(dense)).toMatch(/100\+ intersections.*Benchmarks/);
	const connected = override('local_nh_intersection_density_meets_threshold', { threshold: 150 });
	expect(measure(CONNECTIVITY, connected).statement).not.toMatch(/100/);
	expect(measure(CONNECTIVITY, connected).note).toBe('');
	expect(notes(connected)).not.toMatch(/100\+ intersections/);
	// Setting the published value changes nothing; an earlier run can have used another.
	const same = override('local_nh_population_density_meets_threshold', { threshold: 5700 });
	expect(notes(same)).toBe(notes());
	expect(notes({ outdated: true })).not.toMatch(/5,700|100\+|Benchmarks/);
	expect(measure(CONNECTIVITY, { outdated: true }).statement).not.toMatch(/100/);

	for (const aggregation of [
		{ method: 'metric_regular', grid_size_m: 250 },
		{ method: 'canonical', active_grid_name: 'g1_mollweide_1000m' },
		{ method: 'legacy_grid', cell_size_m: 200 },
		{ method: 'raster_pixels' }
	] as const)
		expect(notes({ config: { aggregation } })).not.toMatch(/100 m/);
	for (const aggregation of [
		{ method: 'metric_regular' },
		{ method: 'canonical', active_grid_name: 'g1_mollweide_100m' },
		{ method: 'legacy_grid' }
	] as const)
		expect(notes({ config: { aggregation } })).toMatch(/100 m/);

	// The settings can have changed since: nothing is said of them.
	expect(notes({ outdated: true })).not.toMatch(/100 m|1 km|weekday/);
	expect(measure(DENSITY, { outdated: true }).statement).not.toMatch(/1 km/);

	const sources = defaultProjectDraft().sources;
	for (const [params, weekday] of [
		[{ time_window: 'saturday_daytime' }, false],
		[{ service_days: ['monday', 'sunday'] }, false],
		[{ time_window: 'weekday_am_peak' }, true]
	] as const) {
		const over = {
			config: { sources: { ...sources, gtfs: [{ loader: 'gtfs_loader', params }] } } as never
		};
		expect(/weekday/.test(notes(over))).toBe(weekday);
		expect(/weekday/.test(measure(EVERY_20, over).note)).toBe(weekday);
	}

	expect(notes({ config: { green_space: { ndvi_threshold: 0.35 } } })).toMatch(/\(NDVI\) 0\.35\+/);
	// Set since the figures were computed, perhaps, the default too.
	for (const ndvi_threshold of [0.35, 0.2])
		expect(notes({ config: { green_space: { ndvi_threshold } }, outdated: true })).not.toMatch(
			/Green cover/
		);
});

test('a map is on the scale of what it measures, as on Analysis and in the report', () => {
	const scaleOf = (slug: string) => measure(slug).map.scale;
	for (const slug of ROWS.access)
		expect(scaleOf(slug)).toBe(scaleOfMetric('sp_access_bar_score', 'access'));
	expect(scaleOf(DENSITY)).toBe(scaleOfMetric('neighbourhood_population_density', 'walkability'));
	expect(scaleOf(CONNECTIVITY)).toBe(
		scaleOfMetric('neighbourhood_intersection_density', 'walkability')
	);
	expect(scaleOf(COVER)).toBe(scaleOfMetric('green_cover_pct', 'green_space'));
	expect(scaleOf(NDVI)).toBe(scaleOfMetric('green_index', 'green_space'));
	expect(scaleOf(NEEDS)).toBe(scaleOfMetric('sp_daily_living_score', 'walkability'));
	expect(scaleOf(INDEX)).toBe(scaleOfMetric('sp_walkability_index', 'walkability'));
	expect(scaleOf(HEAT)).toBe(scaleOfMetric('urban_heat_guhvi_class', 'urban_heat'));
	expect(scaleOf(SURFACE)).toBe(scaleOfLayer('heat_lst'));
});

test('density and intersections are classed by the city’s own fifths', () => {
	for (const slug of [DENSITY, CONNECTIVITY]) {
		const map = measure(slug).map;
		expect(scaleFor(map, undefined)).toBeNull();
		const scale = scaleFor(map, [0, 2000, 4000, 6000, 8000, 10_000])!;
		expect(scale.breaks).toEqual([2000, 4000, 6000, 8000]);
		expect(scale.colors).toEqual(scaleColours('amount', 5));
		expect(scale.breaks.map(formatOf(map, scale))).toEqual(['2,000', '4,000', '6,000', '8,000']);
	}
	// A break is written with the decimals that tell it from the next.
	const map = measure(DENSITY).map;
	const close = scaleFor(map, [1, 1.1, 1.2, 1.3, 1.4, 1.5])!;
	expect(formatOf(map, close)(close.breaks[0])).toBe('1.1');
});

test('vegetation is classed in fifths of the whole, heat vulnerability by its classes 1 to 5', () => {
	const cover = scaleFor(measure(COVER).map, undefined)!;
	expect(cover).toMatchObject({ breaks: [20, 40, 60, 80], min: 0, max: 100 });
	expect(cover.colors).toEqual(scaleColours('vegetation', 5));
	const map = measure(HEAT).map;
	const heat = scaleFor(map, undefined)!;
	expect(heat.breaks).toEqual([1.5, 2.5, 3.5, 4.5]);
	expect(heat.colors).toEqual(scaleColours('heat', 5));
	expect(
		legendClasses(heat, null).map(({ low, high }) => [low, high].map(formatOf(map, heat)))
	).toEqual(['1', '2', '3', '4', '5'].map((value) => [value, value]));
});

test('the legend is given the benchmark, unless the project set its own', () => {
	const benchmarkOf = (slug: string, over: Over = {}) => measure(slug, over).map.benchmark;
	expect(benchmarkOf(DENSITY)).toBe(5700);
	expect(benchmarkOf(CONNECTIVITY)).toBe(100);
	expect(benchmarkOf(COVER)).toBeUndefined();
	expect(benchmarkOf(DENSITY, { outdated: true })).toBeUndefined();
	const overrides = { local_nh_population_density_meets_threshold: { threshold: 4000 } };
	const own = { config: { indicators: { overrides } } as never };
	expect(benchmarkOf(DENSITY, own)).toBeUndefined();
	expect(benchmarkOf(CONNECTIVITY, own)).toBe(100);
});
