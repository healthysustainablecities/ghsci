import { expect, test } from 'vitest';
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { BENCHMARK_RAMP, GREEN_RAMP, HEAT_RAMP, MAP_INK, WALK_RAMP } from './profile.js';
import { classesOf, definitions, heatPeriod, topicViews } from './topics.js';

const walkSlug = (key: string) => `pop_pct_access_500m_${key}_score`;
const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const FOOD = walkSlug('fresh_food_market');
const EVERY_20 = walkSlug('pt_gtfs_freq_20');
const LARGE_GREEN = walkSlug('large_public_green_space');
const COVER = 'green_cover_pct';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
const ROWS = {
	access: [
		FOOD,
		walkSlug('convenience'),
		walkSlug('pt_any'),
		EVERY_20,
		walkSlug('public_open_space_any'),
		walkSlug('public_open_space_large')
	],
	eating: ['restaurant', 'cafe', 'fast_food', 'bar', 'pub', 'food_court'].map(walkSlug),
	walkability: [DENSITY, CONNECTIVITY],
	'green-heat': [LARGE_GREEN, COVER, SURFACE, HEAT]
};
// Not in the page's order.
const ALL = Object.values(ROWS).flat().reverse();

const metric = (key: string, slug: string, display = 'shown') =>
	({ key, display, grains: [{ grain: 'region', slug }] }) as unknown as ProjectMetric;

type Over = {
	slugs?: string[];
	figures?: CityFigure[];
	metrics?: ProjectMetric[];
	window?: [string, string] | null;
	config?: Partial<ProjectDraftConfig>;
	outdated?: boolean;
};
const inputOf = (over: Over) => ({
	metrics: over.metrics ?? [],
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
		'Eating out',
		'Walkability',
		'Green and heat'
	]);
});

test('every map has a colour and a name per class', () => {
	for (const { map } of views().flatMap(({ measures }) => measures)) {
		const { breaks, ramp, bands } = classesOf(map!, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])!;
		expect(ramp).toHaveLength(breaks.length + 1);
		expect(bands).toHaveLength(ramp.length);
	}
});

test('a walk: the share, the distance and the place, and its map', () => {
	const one = measure(FOOD, figure(FOOD, 56.35, { distances_m: [500], gradual: false }));
	expect(one.text).toBe('56%');
	expect(one.residents).toBe(56.35);
	expect(one.statement).toBe('of residents live within a 500 m walk of a food market');
	expect(one.map).toMatchObject({
		source: { access: 'fresh_food_market' },
		title: 'Walk to a food market',
		breaks: [500, 1000, 1500]
	});
	expect(classesOf(one.map!, undefined)!.bands).toEqual(['<500 m', '<1 km', '<1.5 km', '≥1.5 km']);
});

test('a walk scored with other distances, or gradually, says so', () => {
	const two = measure(FOOD, figure(FOOD, 60, { distances_m: [800, 400], gradual: false }));
	expect(two.statement).toBe('of residents live within a 800 m or 400 m walk of a food market');
	expect(two.map!.breaks).toEqual([400, 800, 1200]);
	// No class starts past the end of the search.
	const far = measure(FOOD, figure(FOOD, 60, { distances_m: [1000], gradual: false })).map!;
	expect(classesOf(far, undefined, 2000)).toMatchObject({
		breaks: [1000],
		bands: ['<1 km', '≥1 km']
	});
	const gradual = measure(FOOD, figure(FOOD, 60, { distances_m: [500], gradual: true }));
	expect(gradual.statement).toMatch(/average gradual score/);
	// Not so many residents of a hundred: no dots.
	expect(gradual.residents).toBeNull();
});

test('a share next to none or all is not rounded to it', () => {
	const text = (value: number) => measure(FOOD, figure(FOOD, value)).text;
	expect([0, 0.42, 2.15, 99.6, 100].map(text)).toEqual(['0%', '0.4%', '2%', '99.6%', '100%']);
});

test('vegetation and temperature are not shares of residents', () => {
	for (const slug of [COVER, SURFACE]) expect(measure(slug).residents).toBeNull();
	expect(measure(SURFACE).text).toBe('31.4 °C');
	expect(measure(SURFACE).map).toMatchObject({ source: { layer: 'heat_lst' }, breaks: null });
	expect(measure(HEAT).residents).toBe(31.4);
});

test('temperature is classed by the city’s own fifths, once its values are known', () => {
	const map = measure(SURFACE).map!;
	expect(classesOf(map, undefined)).toBeNull();
	expect(classesOf(map, [30, 32, 34, 36, 38, 40])!.breaks).toEqual([32, 34, 36, 38]);
	// Equal fifths are one class, not several of no width.
	const flat = classesOf(map, [30, 30, 30, 30, 30])!;
	expect(flat.breaks).toEqual([30]);
	expect(flat.ramp).toHaveLength(2);
});

test('shown but not computed: a row that says so, without a map', () => {
	const over = { slugs: [FOOD], metrics: [metric('heat', HEAT), metric('food', FOOD)] };
	expect(rowsOf(over)).toEqual({ access: [FOOD], 'green-heat': [HEAT] });
	expect(measure(HEAT, over)).toMatchObject({
		text: null,
		residents: null,
		map: null,
		statement: 'Heat vulnerability has not been measured in this project.'
	});
	expect(measure(FOOD, over).metric).toBe('food');
});

test('a metric hidden or off has no row, and a topic left empty goes', () => {
	for (const display of ['hidden', 'off']) {
		const rows = rowsOf({
			metrics: [metric('a', DENSITY, display), metric('b', CONNECTIVITY, display)]
		});
		expect(rows).not.toHaveProperty('walkability');
		expect(rows.access).toEqual(ROWS.access);
		// Nor when it was never computed.
		expect(rowsOf({ slugs: [], metrics: [metric('a', DENSITY, display)] })).toEqual({});
	}
});

test('the notes, word for word', () => {
	expect(notes()).toBe(
		'Shares weight 100 m grid squares by estimated residents. Average scheduled interval between departures, weekday timetable (GTFS), in the time window set for the project. Density: 5,700+ residents per km² within a 1 km walk. Connectivity: 100+ intersections per km². Benchmarks associated with walking for transport (Lancet Global Health, 2022); not predictions. Large green space: public open space of 1 ha+ with vegetation index 0.2+. Vegetation cover: share of valid Sentinel-2 pixels with annual mean vegetation index 0.2+. Surface temperature: Landsat 8, May 1 – August 31, 2026, averaged over grid squares weighted by residents. Not air temperature. Heat vulnerability index (Turner et al., 2025): exposure, sensitivity, adaptive capacity; class 5 of 5. Shares leave out residents of squares without a class.'
	);
	// Of what is measured only.
	expect(notes({ slugs: [FOOD], metrics: [metric('heat', HEAT)] })).toBe(
		'Shares weight 100 m grid squares by estimated residents.'
	);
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
	const overrides = (slug: string, params: Record<string, unknown>) => ({
		indicators: { overrides: { [slug]: params }, display: {} }
	});
	const near = { config: overrides('sp_local_nh_avg_pop_density', { density_buffer_m: 800 }) };
	expect(notes(near)).not.toMatch(/1 km/);
	expect(measure(DENSITY, near).statement).not.toMatch(/1 km/);
	expect(measure(DENSITY).statement).toMatch(/1 km/);

	const dense = {
		config: overrides('local_nh_population_density_meets_threshold', { threshold: 4000 })
	};
	expect(measure(DENSITY, dense).statement).toBe(
		'of residents live in neighbourhoods that meet the density threshold set for the project'
	);
	expect(measure(DENSITY, dense).note).toBe('');
	expect(notes(dense)).not.toMatch(/5,700/);
	expect(notes(dense)).toMatch(/100\+ intersections.*Benchmarks/);
	const connected = {
		config: overrides('local_nh_intersection_density_meets_threshold', { threshold: 150 })
	};
	expect(measure(CONNECTIVITY, connected).statement).not.toMatch(/100/);
	expect(measure(CONNECTIVITY, connected).note).toBe('');
	expect(notes(connected)).not.toMatch(/100\+ intersections/);
	// Setting the published value changes nothing; an earlier run can have used another.
	const same = {
		config: overrides('local_nh_population_density_meets_threshold', { threshold: 5700 })
	};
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

	expect(notes({ config: { green_space: { ndvi_threshold: 0.35 } } })).toMatch(/index 0\.35\+/);
	// Set since the figures were computed, perhaps, the default too.
	for (const ndvi_threshold of [0.35, 0.2])
		expect(notes({ config: { green_space: { ndvi_threshold } }, outdated: true })).not.toMatch(
			/vegetation index/
		);
});

// Machado et al. (2009), full severity, on linear RGB.
const VISION = {
	normal: [1, 0, 0, 0, 1, 0, 0, 0, 1],
	protan: [
		0.152286, 1.052583, -0.204868, 0.114503, 0.786281, 0.099216, -0.003882, -0.048116, 1.051998
	],
	deutan: [
		0.367322, 0.860646, -0.227968, 0.280085, 0.672501, 0.047413, -0.01182, 0.04294, 0.968881
	],
	tritan: [
		1.255528, -0.076749, -0.178779, -0.078411, 0.930809, 0.147602, 0.004733, 0.691367, 0.3039
	]
};
/** A colour as `matrix`'s reader sees it, in OKLab. */
function seen(hex: string, matrix: number[]): number[] {
	const rgb = [1, 3, 5].map((at) => {
		const c = parseInt(hex.slice(at, at + 2), 16) / 255;
		return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
	});
	const [r, g, b] = [0, 3, 6].map((row) =>
		Math.min(
			1,
			Math.max(
				0,
				rgb.reduce((sum, c, i) => sum + c * matrix[row + i], 0)
			)
		)
	);
	const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
	const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
	const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
	return [
		0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
		1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
		0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
	];
}

const apart = (a: string, b: string, matrix: number[]) => {
	const [x, y] = [seen(a, matrix), seen(b, matrix)];
	return Math.hypot(...x.map((value, i) => value - y[i]));
};

test('the grey of no result stays apart from every band and shows on its basemap', () => {
	for (const matrix of Object.values(VISION))
		for (const [grey, basemap] of [
			[MAP_INK.light.noResult, '#f2f3f0'],
			[MAP_INK.dark.noResult, '#0e0e0e']
		]) {
			for (const band of WALK_RAMP) expect(apart(grey, band, matrix)).toBeGreaterThan(0.07);
			expect(apart(grey, basemap, matrix)).toBeGreaterThan(0.23);
		}
});

test('classes stay apart from each other and from both basemaps, colour-blind or not', () => {
	for (const ramp of [WALK_RAMP, BENCHMARK_RAMP, GREEN_RAMP, HEAT_RAMP])
		for (const matrix of Object.values(VISION)) {
			ramp.forEach((colour, i) => {
				for (const other of ramp.slice(i + 1))
					expect(apart(colour, other, matrix)).toBeGreaterThan(0.07);
				for (const basemap of ['#f2f3f0', '#0e0e0e'])
					expect(apart(colour, basemap, matrix)).toBeGreaterThan(0.07);
			});
		}
});
