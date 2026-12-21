import { expect, test } from 'vitest';
import type { ProjectMetric } from '#lib/api/metrics.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { HEAT_BREAKS, HEAT_RAMP, MAP_INK, MINUTE_RAMP, WALK_BREAKS, WALK_RAMP } from './profile.js';
import { heatPeriod, sourcesLine, topicViews } from './topics.js';

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const FOOD = 'pop_pct_access_500m_fresh_food_market_score';
const STORE = 'pop_pct_access_500m_convenience_score';
const ANY_STOP = 'pop_pct_access_500m_pt_any_score';
const EVERY_20 = 'pop_pct_access_500m_pt_gtfs_freq_20_score';
const EVERY_30 = 'pop_pct_access_500m_pt_gtfs_freq_30_score';
const LARGE_GREEN = 'pop_pct_access_500m_large_public_green_space_score';
const OPEN_SPACE = 'pop_pct_access_500m_public_open_space_any_score';
const COVER = 'green_cover_pct';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
// Not in the page's order.
const ALL = [SURFACE, HEAT, COVER, OPEN_SPACE, LARGE_GREEN, EVERY_30, EVERY_20, ANY_STOP].concat(
	STORE,
	FOOD,
	CONNECTIVITY,
	DENSITY
);

const metric = (key: string, slug: string, display = 'shown') =>
	({ key, display, grains: [{ grain: 'region', slug }] }) as unknown as ProjectMetric;

function views(
	over: {
		slugs?: string[];
		metrics?: ProjectMetric[];
		window?: [string, string] | null;
		config?: Partial<ProjectDraftConfig>;
	} = {}
) {
	return topicViews({
		metrics: over.metrics ?? [],
		figures: (over.slugs ?? ALL).map((slug, value) => ({ slug, value })),
		heatWindow: over.window === undefined ? ['2026-05-01', '2026-08-31'] : over.window,
		config: { ...defaultProjectDraft(), ...over.config }
	});
}
const ids = (list: ReturnType<typeof views>) => list.map((topic) => topic.id);
const slugsOf = (list: ReturnType<typeof views>, id: string) =>
	list.find((topic) => topic.id === id)?.figures.map((figure) => figure.slug);
const definitionOf = (list: ReturnType<typeof views>, id: string) =>
	list
		.find((topic) => topic.id === id)
		?.definition.join(' ')
		// `formatRange` spaces its dash with thin spaces.
		.replace(/\s/g, ' ');
const mapOf = (list: ReturnType<typeof views>, id: string) =>
	list.find((topic) => topic.id === id)?.map;

test('four topics, their figures and maps, in the page’s order', () => {
	const all = views();
	expect(ids(all)).toEqual(['walkability', 'transport', 'green', 'heat']);
	expect(all.map((topic) => topic.title)).toEqual([
		'Walkability and destination access',
		'Public transport access',
		'Public open space and green cover',
		'Urban heat exposure and vulnerability'
	]);
	expect(slugsOf(all, 'walkability')).toEqual([DENSITY, CONNECTIVITY, FOOD, STORE]);
	expect(slugsOf(all, 'transport')).toEqual([ANY_STOP, EVERY_20, EVERY_30]);
	expect(slugsOf(all, 'green')).toEqual([LARGE_GREEN, OPEN_SPACE, COVER]);
	expect(slugsOf(all, 'heat')).toEqual([HEAT, SURFACE]);
	expect(all.map((topic) => topic.map?.source)).toEqual([
		{ grid: 'local_walkability' },
		{ access: 'pt_gtfs_freq_20' },
		{ access: 'large_public_green_space' },
		{ grid: 'urban_heat_guhvi_class' }
	]);
	expect(all.map((topic) => topic.metric)).toEqual([
		'sp_walkability_index',
		'sp_access_pt_gtfs_freq_20_score',
		'sp_access_large_public_green_space_score',
		'urban_heat_guhvi_class'
	]);
	for (const { map } of all) {
		expect(map!.ramp).toHaveLength(map!.breaks.length + 1);
		expect(map!.bands).toHaveLength(map!.ramp.length);
	}
	expect(mapOf(all, 'walkability')!.bands).toEqual([
		'<−3',
		'−3 to −1.5',
		'−1.5 to 0',
		'0 to 1.5',
		'1.5 to 3',
		'≥3'
	]);
});

test('the definition panels, word for word', () => {
	const all = views();
	expect(definitionOf(all, 'walkability')).toBe(
		'Density: 5,700+ residents per km² within a 1 km walk. Connectivity: 100+ intersections per km². Benchmarks associated with walking for transport (Lancet Global Health, 2022); not predictions. Shares weight 100 m grid squares by estimated residents. Sources: OpenStreetMap; population raster.'
	);
	expect(definitionOf(all, 'transport')).toBe(
		'Average scheduled interval between departures, weekday timetable (GTFS), in the time window set for the project. Sources: GTFS; OpenStreetMap.'
	);
	expect(definitionOf(all, 'green')).toBe(
		'Large green space: public open space of 1 ha+ with vegetation index 0.2+. Vegetation cover: share of valid Sentinel-2 pixels with annual mean vegetation index 0.2+. Sources: OpenStreetMap; Copernicus Sentinel-2.'
	);
	expect(definitionOf(all, 'heat')).toBe(
		'Heat vulnerability index (Turner et al., 2025): exposure, sensitivity, adaptive capacity; class 5 of 5. Surface temperature: Landsat 8, May 1 – August 31, 2026, averaged over grid squares weighted by residents. Not air temperature. Sources: Landsat 8, Sentinel, MODIS, WorldPop via Google Earth Engine.'
	);
});

test('without timetables: any stop only, in the figures, the map and the panel', () => {
	const list = views({ slugs: ALL.filter((slug) => !slug.includes('gtfs')) });
	expect(slugsOf(list, 'transport')).toEqual([ANY_STOP]);
	const map = mapOf(list, 'transport')!;
	expect(map.source).toEqual({ access: 'pt_any' });
	expect(map.title).toBe('Walk to any transport stop');
	expect(map.alt('Parma')).toMatch(/public transport stop of any kind/);
	expect(list.find((topic) => topic.id === 'transport')?.metric).toBe('sp_access_pt_any_score');
	expect(definitionOf(list, 'transport')).toBe('Sources: OpenStreetMap.');
	expect(sourcesLine(list)).not.toMatch(/GTFS/);
});

test('without heat or greenness results nothing of them is left', () => {
	const list = views({ slugs: ALL.filter((slug) => ![HEAT, SURFACE].includes(slug)) });
	expect(ids(list)).toEqual(['walkability', 'transport', 'green']);
	expect(sourcesLine(list)).not.toMatch(/Landsat|heat/i);

	const plain = views({ slugs: [OPEN_SPACE] });
	expect(ids(plain)).toEqual(['green']);
	// The walk to any public open space stands in for the one to a large green space.
	const map = mapOf(plain, 'green')!;
	expect(map.source).toEqual({ access: 'public_open_space_any' });
	expect(map.title).toBe('Walk to any public open space');
	expect(map.alt('Parma')).toMatch(/public open space of any kind/);
	expect(plain[0].metric).toBe('sp_access_public_open_space_any_score');
	expect(mapOf(views({ slugs: [COVER] }), 'green')).toBeNull();
	expect(definitionOf(plain, 'green')).toBe('Sources: OpenStreetMap.');
	expect(sourcesLine(plain)).toBe(
		'© OpenStreetMap contributors (ODbL) · population raster estimate'
	);
});

test('a metric hidden or off takes its row, its map and its topic', () => {
	for (const display of ['hidden', 'off']) {
		const some = views({
			metrics: [
				metric('sp_access_pt_gtfs_freq_20_score', EVERY_20, display),
				metric('sp_access_pt_any_score', ANY_STOP),
				metric('sp_walkability_index', 'pop_walkability', display)
			]
		});
		expect(slugsOf(some, 'transport')).toEqual([ANY_STOP, EVERY_30]);
		expect(mapOf(some, 'transport')).toBeNull();
		// The link opens a metric the project still lists.
		expect(some.find((topic) => topic.id === 'transport')?.metric).toBe('sp_access_pt_any_score');
		expect(mapOf(some, 'walkability')).toBeNull();
		expect(slugsOf(some, 'walkability')).toHaveLength(4);

		const none = views({
			metrics: [metric('a', HEAT, display), metric('b', SURFACE, display)]
		});
		expect(ids(none)).not.toContain('heat');
	}
});

test('no heat period: its wording is left out', () => {
	const list = views({ window: null });
	const label = (from: typeof list) =>
		from.find((topic) => topic.id === 'heat')?.figures[1].label.replace(/\s/g, ' ');
	expect(label(list)).toBe('mean surface temperature');
	expect(label(views())).toBe('mean surface temperature, May – August 2026');
	expect(definitionOf(list, 'heat')).toContain(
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
	const panel = (id: string, config: Partial<ProjectDraftConfig>) =>
		definitionOf(views({ config }), id)!;
	const overrides = (slug: string, params: Record<string, unknown>) => ({
		indicators: { overrides: { [slug]: params }, display: {} }
	});

	expect(
		panel('walkability', overrides('sp_local_nh_avg_pop_density', { density_buffer_m: 800 }))
	).not.toMatch(/1 km/);
	for (const aggregation of [
		{ method: 'metric_regular', grid_size_m: 250 },
		{ method: 'canonical', active_grid_name: 'g1_mollweide_1000m' },
		{ method: 'legacy_grid', cell_size_m: 200 },
		{ method: 'raster_pixels' }
	] as const)
		expect(panel('walkability', { aggregation })).not.toMatch(/100 m/);
	for (const aggregation of [
		{ method: 'metric_regular' },
		{ method: 'canonical', active_grid_name: 'g1_mollweide_100m' },
		{ method: 'legacy_grid' }
	] as const)
		expect(panel('walkability', { aggregation })).toMatch(/100 m/);

	const sources = defaultProjectDraft().sources;
	const feed = (params: object) =>
		({ sources: { ...sources, gtfs: [{ loader: 'gtfs_loader', params }] } }) as never;
	expect(panel('transport', feed({ time_window: 'saturday_daytime' }))).not.toMatch(/weekday/);
	expect(panel('transport', feed({ service_days: ['monday', 'sunday'] }))).not.toMatch(/weekday/);
	expect(panel('transport', feed({ time_window: 'weekday_am_peak' }))).toMatch(/weekday/);

	expect(panel('green', { green_space: { ndvi_threshold: 0.35 } })).toBe(
		'Large green space: public open space of 1 ha+ with vegetation index 0.35+. Vegetation cover: share of valid Sentinel-2 pixels with annual mean vegetation index 0.35+. Sources: OpenStreetMap; Copernicus Sentinel-2.'
	);
	expect(panel('heat', { urban_heat: { method: 'legacy_open' } })).not.toMatch(/Earth Engine/);

	// Classed around the city's average, so it cannot draw another reference.
	expect(
		mapOf(
			views({ config: overrides('sp_walkability_index', { reference: 'benchmark' }) }),
			'walkability'
		)
	).toBeNull();
});

test('the footer credits the residents and the data of the heat method', () => {
	const credits = (slugs: string[], config: Partial<ProjectDraftConfig> = {}) =>
		sourcesLine(views({ slugs, config })).split(' · ');
	const population = 'population raster estimate';
	for (const slug of [ANY_STOP, OPEN_SPACE, HEAT, SURFACE])
		expect(credits([slug])).toContain(population);
	expect(credits([COVER])).not.toContain(population);
	expect(credits(ALL).filter((credit) => credit === population)).toHaveLength(1);

	const heat = [
		'MODIS (NASA LP DAAC)',
		'WorldPop age structure (CC BY 4.0)',
		'Global LCZ map (Demuzere et al., 2022, CC BY 4.0)',
		'Subnational Human Development Index (Global Data Lab)'
	];
	const grdi = 'GRDI v1 (CIESIN, NASA SEDAC, CC BY 4.0)';
	expect(credits([HEAT])).toEqual(expect.arrayContaining(heat));
	expect(credits([HEAT])).not.toContain(grdi);
	expect(credits([HEAT], { urban_heat: { method: 'legacy_open' } })).toEqual(
		expect.arrayContaining([...heat, grdi])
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
			for (const band of MINUTE_RAMP) expect(apart(grey, band, matrix)).toBeGreaterThan(0.07);
			expect(apart(grey, basemap, matrix)).toBeGreaterThan(0.23);
		}
});

test('classes stay apart from each other and from both basemaps, colour-blind or not', () => {
	expect(WALK_RAMP).toHaveLength(WALK_BREAKS.length + 1);
	expect(HEAT_RAMP).toHaveLength(HEAT_BREAKS.length + 1);
	for (const ramp of [MINUTE_RAMP, WALK_RAMP, HEAT_RAMP])
		for (const matrix of Object.values(VISION)) {
			ramp.forEach((colour, i) => {
				for (const other of ramp.slice(i + 1))
					expect(apart(colour, other, matrix)).toBeGreaterThan(0.07);
				for (const basemap of ['#f2f3f0', '#0e0e0e'])
					expect(apart(colour, basemap, matrix)).toBeGreaterThan(0.07);
			});
		}
});
