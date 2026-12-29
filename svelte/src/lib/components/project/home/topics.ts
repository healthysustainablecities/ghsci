// The topics of the city profile: what each measures, how a measure reads, and the map
// that goes with it. A measure without a result, or one the project hides, is absent.
import {
	Bus,
	Clock,
	Coffee,
	Croissant,
	Footprints,
	Hamburger,
	Leaf,
	ListChecks,
	MapPin,
	ShoppingBasket,
	Store,
	Sun,
	Thermometer,
	TreeDeciduous,
	Trees,
	Users,
	Utensils,
	Waypoints,
	Wine,
	Beer
} from '@lucide/svelte';
import type { Component } from 'svelte';
import type { CityFigure } from '#lib/api/citySummary.js';
import { windowDays, type TimeWindow } from '#lib/api/gtfs.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import {
	classedScale,
	exactDistance,
	fixedScaleFor,
	percentText,
	type ChoroplethScale
} from '#lib/choropleth/index.js';
import { rangeOfMetric, scaleColours, type ScaleName } from '#lib/colours/index.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { formatNumber } from '#lib/utils.js';
import { share, visibleFigures } from './profile.js';

export type MeasureMap = {
	/** Where its raster comes from: a destination's access view, a grid result, or an
	 *  input layer of the map. */
	source: { access: string } | { grid: string } | { layer: string };
	title: string;
	/** The classes its unit has in every city. Without them a walk has its own
	 *  (`walkingScale`), and any other map the city's own quantiles; Analysis and the PDF
	 *  report class the same values the same way. */
	fixed?: ReturnType<typeof fixedScaleFor>;
	scale: ScaleName;
	/** The value the legend marks as the benchmark. */
	benchmark?: number;
	/** A limit with its unit, where the legend names a class. */
	formatUnit?: (value: number) => string;
	/** The decimals its limits are written with, at least. */
	digits?: number;
	/** Drawn from the streets' sample points: a square without one has no colour. */
	streets?: boolean;
};

export type Measure = {
	slug: string;
	/** The published metric its Analysis link opens; null where none is known. */
	metric: string | null;
	icon: Component;
	/** The heading it stands under, in a topic that has them. */
	heading: string | null;
	name: string;
	/** The figure as written; null for a map that has none for the whole city. */
	text: string | null;
	/** Of 100 residents, how many: what the dots draw. Null for any other figure. */
	residents: number | null;
	/** What the figure says, after it. */
	statement: string;
	note: string;
	map: MeasureMap;
};

export type TopicView = { id: string; title: string; icon: Component; measures: Measure[] };

export type TopicInput = {
	metrics: readonly ProjectMetric[];
	/** The city summary's figures, before the project's display choices. */
	figures: readonly CityFigure[];
	/** First and last day of the surface-temperature period. */
	heatWindow: readonly string[] | null;
	config: ProjectDraftConfig;
	/** The settings can have changed since the figures were computed. */
	outdated: boolean;
};

type Walk = CityFigure['walk'];
type Row = {
	slug: string;
	icon: Component;
	name: () => string;
	heading?: () => string;
	/** The figure is not a share of residents: how it is written, or null for none. */
	text?: ((value: number) => string) | null;
	statement: (input: TopicInput, walk: Walk) => string;
	note?: (input: TopicInput) => string;
	map: (input: TopicInput) => MeasureMap;
	/** Left out where the project's settings give it another meaning. */
	shown?: (input: TopicInput) => boolean;
};

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const REGULAR = 'pop_pct_access_500m_pt_gtfs_freq_20_score';
const VEGETATION = 'green_cover_pct';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const TEMPERATURE = 'pop_urban_heat_land_surface_temp_c';
const NEEDS = 'pop_pct_all_daily_needs';
const INDEX = 'pop_walkability';
const NDVI = 'green_index';

/** The walk of an access share; 500 m, which its slug names, when that is unknown. */
const distancesOf = (walk: Walk): number[] =>
	walk?.distances_m?.length ? walk.distances_m : [500];

/** "500 m", or "400 m or 800 m" where a figure was scored with several. */
const walkText = (walk: Walk): string =>
	new Intl.ListFormat(getLocale(), { type: 'disjunction' }).format(
		distancesOf(walk).map(exactDistance)
	);

/** An access share: residents within a walk of the nearest `key`. */
function walkTo(
	key: string,
	icon: Component,
	name: () => string,
	place: () => string,
	note?: Row['note']
): Row {
	return {
		slug: `pop_pct_access_500m_${key}_score`,
		icon,
		name,
		note,
		statement: (_, walk) => m.measure_walk_statement({ place: place(), distance: walkText(walk) }),
		map: () => ({
			source: { access: key },
			title: m.access_legend_distance(),
			scale: 'access',
			streets: true
		})
	};
}

const gridMap = (
	grid: string,
	title: () => string,
	scale: ScaleName,
	more: (input: TopicInput) => Partial<MeasureMap> = () => ({})
): Row['map'] => {
	return (input) => ({ source: { grid }, title: title(), scale, ...more(input) });
};

/** `rows` under one heading. */
const under = (heading: () => string, ...rows: Row[]): Row[] =>
	rows.map((row) => ({ ...row, heading }));

/** How many of three are near: a class for each of 0, 1, 2 and 3. */
const OF_THREE: ReturnType<typeof fixedScaleFor> = {
	domain: [-0.5, 3.5],
	classification: { method: 'equal', classes: 4 },
	ends: { whole: true }
};

const TOPICS: readonly { id: string; title: () => string; icon: Component; rows: Row[] }[] = [
	{
		id: 'access',
		title: m.topic_access,
		icon: MapPin,
		rows: [
			...under(
				m.measure_heading_needs,
				walkTo(
					'fresh_food_market',
					ShoppingBasket,
					m.measure_food_market,
					m.place_food_market,
					m.measure_food_market_note
				),
				walkTo(
					'convenience',
					Store,
					m.measure_convenience,
					m.place_convenience,
					m.measure_convenience_note
				)
			),
			...under(
				m.measure_heading_transport,
				walkTo('pt_any', Bus, m.measure_transport_stop, m.place_transport_stop),
				walkTo(
					'pt_gtfs_freq_20',
					Clock,
					m.measure_regular_transport,
					m.place_regular_transport,
					({ config, outdated }) =>
						!outdated && weekdayTimetable(config)
							? m.measure_regular_transport_weekday()
							: m.measure_regular_transport_note()
				)
			),
			...under(
				m.measure_heading_open_space,
				walkTo('public_open_space_any', Trees, m.measure_any_open_space, m.place_any_open_space),
				walkTo(
					'public_open_space_large',
					TreeDeciduous,
					m.measure_large_open_space,
					m.place_large_open_space,
					m.measure_large_open_space_note
				)
			),
			...under(
				m.measure_heading_eating,
				walkTo('restaurant', Utensils, m.measure_restaurant, m.place_restaurant),
				walkTo('cafe', Coffee, m.measure_cafe, m.place_cafe),
				walkTo('fast_food', Hamburger, m.measure_fast_food, m.place_fast_food),
				walkTo('bar', Wine, m.measure_bar, m.place_bar),
				walkTo('pub', Beer, m.measure_pub, m.place_pub),
				walkTo('food_court', Croissant, m.measure_food_court, m.place_food_court)
			)
		]
	},
	{
		id: 'walkability',
		title: m.topic_walkability,
		icon: Footprints,
		rows: [
			{
				slug: NEEDS,
				icon: ListChecks,
				name: m.measure_needs,
				statement: (_, walk) => m.measure_needs_statement({ distance: walkText(walk) }),
				note: m.measure_needs_note,
				// The weighted mean is no count of them, so its map is the share itself: also
				// of results out of date, whose formula is not known.
				map: (input) =>
					input.outdated || settingOf(input, 'sp_daily_living_score', 'formula') === 'weighted_mean'
						? {
								source: { grid: 'pct_all_daily_needs' },
								title: m.measure_needs(),
								scale: 'access',
								fixed: fixedScaleFor('percent'),
								formatUnit: percentText,
								streets: true
							}
						: {
								source: { grid: 'local_daily_living' },
								title: m.measure_needs_map(),
								scale: 'access',
								fixed: OF_THREE,
								streets: true
							}
			},
			{
				// Each place against the city's own average, so the city has no figure.
				slug: INDEX,
				icon: Footprints,
				name: m.measure_walkability,
				text: null,
				shown: (input) => settingOf(input, 'sp_walkability_index', 'reference') !== 'benchmark',
				// Of results out of date, what they were compared with is not known.
				statement: ({ outdated }) =>
					outdated ? m.measure_walkability_statement_outdated() : m.measure_walkability_statement(),
				note: m.measure_walkability_note,
				map: gridMap(
					'local_walkability',
					m.measure_walkability_map,
					'midpoint',
					({ outdated }) => ({
						...(outdated && { title: m.measure_walkability() }),
						fixed: fixedScaleFor(null, rangeOfMetric('sp_walkability_index')),
						streets: true
					})
				)
			},
			{
				slug: DENSITY,
				icon: Users,
				name: m.measure_density,
				statement: (input) =>
					!publishedThreshold(input, 'population')
						? m.measure_density_threshold()
						: oneKilometre(input.config)
							? m.measure_density_statement()
							: m.measure_density_benchmark(),
				note: (input) => (publishedThreshold(input, 'population') ? m.measure_density_note() : ''),
				map: gridMap('local_nh_population_density', m.measure_density_map, 'amount', (input) =>
					benchmarkOf(input, 'population')
				)
			},
			{
				slug: CONNECTIVITY,
				icon: Waypoints,
				name: m.measure_intersections,
				statement: (input) =>
					publishedThreshold(input, 'intersection')
						? m.measure_intersections_statement()
						: m.measure_intersections_threshold(),
				note: (input) =>
					publishedThreshold(input, 'intersection') ? m.measure_density_note() : '',
				map: gridMap(
					'local_nh_intersection_density',
					m.measure_intersections_map,
					'amount',
					(input) => benchmarkOf(input, 'intersection')
				)
			}
		]
	},
	{
		id: 'green-heat',
		title: m.topic_green_heat,
		icon: Leaf,
		rows: [
			{
				slug: VEGETATION,
				icon: Leaf,
				name: m.measure_vegetation,
				text: share,
				statement: () => m.measure_vegetation_statement(),
				note: (input) =>
					input.outdated ? '' : m.measure_vegetation_note({ ndvi: ndviLimit(input.config) }),
				map: gridMap('grid_green_cover_pct', m.measure_vegetation_map, 'vegetation', () => ({
					fixed: fixedScaleFor('percent'),
					formatUnit: percentText
				}))
			},
			{
				slug: NDVI,
				icon: Trees,
				name: m.measure_ndvi,
				text: (value) =>
					formatNumber(value, { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
				statement: () => m.measure_ndvi_statement(),
				note: m.measure_ndvi_note,
				map: gridMap('grid_green_index', m.measure_ndvi, 'vegetation', () => ({ digits: 2 }))
			},
			{
				slug: TEMPERATURE,
				icon: Thermometer,
				name: m.measure_temperature,
				text: (value) =>
					m.raster_unit_celsius({
						value: formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
					}),
				statement: ({ heatWindow }) => {
					const period = heatPeriod(heatWindow, true);
					return period
						? m.topic_figure_surface_temperature_period({ period })
						: m.topic_figure_surface_temperature();
				},
				note: m.measure_temperature_note,
				map: () => ({
					source: { layer: 'heat_lst' },
					title: m.measure_temperature_map(),
					scale: 'heat',
					digits: 1
				})
			},
			{
				slug: HEAT,
				icon: Sun,
				name: m.measure_heat,
				statement: () => m.measure_heat_statement(),
				note: m.measure_heat_note,
				map: gridMap('urban_heat_guhvi_class', m.measure_heat_map, 'heat', () => ({
					fixed: fixedScaleFor(null, rangeOfMetric('urban_heat_guhvi_class'))
				}))
			}
		]
	}
];

/** The topics of a project, each with the measures it has a result of and does not hide. */
export function topicViews(input: TopicInput): TopicView[] {
	const figures = new Map(
		visibleFigures(input.metrics, input.figures).map((figure) => [figure.slug, figure])
	);
	return TOPICS.flatMap(({ id, title, icon, rows }) => {
		const measures = rows.flatMap((row): Measure[] => {
			const figure = figures.get(row.slug);
			if (!figure || row.shown?.(input) === false) return [];
			const { value, walk } = figure;
			const metric = input.metrics.find(({ grains }) =>
				grains.some((grain) => grain.slug === row.slug)
			);
			return [
				{
					slug: row.slug,
					icon: row.icon,
					heading: row.heading?.() ?? null,
					name: row.name(),
					metric: metric?.key ?? null,
					text: row.text === null ? null : (row.text ?? share)(value),
					residents: row.text === undefined ? value : null,
					statement: row.statement(input, walk),
					note: row.note?.(input) ?? '',
					map: row.map(input)
				}
			];
		});
		return measures.length ? [{ id, title: title(), icon, measures }] : [];
	});
}

/** The classes of `map`: null while one classed by its own values waits for their sorted
 *  `sample`. A walk's come with its raster (`MapRaster.own`). */
export function scaleFor(map: MeasureMap, sample: number[] | undefined): ChoroplethScale | null {
	if (!map.fixed && !sample?.length) return null;
	return classedScale(sample ?? [], map.fixed, (classes) => scaleColours(map.scale, classes));
}

/** How the legend's table writes a limit of the `scale` of `map`: in full. */
export const formatOf = (map: MeasureMap, scale: ChoroplethScale) =>
	distinctly(scale.breaks, map.digits);

/** A writer of `values` with as few decimals, from `digits` up, as tell them apart. */
function distinctly(values: number[], digits = 0): (value: number) => string {
	const writer = (places: number) => (value: number) =>
		formatNumber(value, { minimumFractionDigits: places, maximumFractionDigits: places });
	const tells = (places: number) => new Set(values.map(writer(places))).size === values.length;
	return writer([digits, digits + 1, digits + 2].find(tells) ?? 3);
}

// --- how the figures are measured ---------------------------------------------------
// Each sentence below holds for the published method. Where the project sets it
// otherwise, the sentence is left out rather than said wrongly.
// ponytail: read from the settings, as no response carries a result's parameters; they
// can have changed since the run, so none is said of results that are out of date.

/** An indicator's parameter, where the project sets it. */
const settingOf = ({ config }: TopicInput, slug: string, name: string): unknown =>
	config.indicators?.overrides?.[slug]?.[name];

const ndviLimit = ({ green_space }: ProjectDraftConfig): string =>
	formatNumber(green_space?.ndvi_threshold ?? 0.2);

const oneKilometre = ({ indicators }: ProjectDraftConfig): boolean =>
	Number(indicators?.overrides?.sp_local_nh_avg_pop_density?.density_buffer_m ?? 1000) === 1000;

const PUBLISHED_THRESHOLD = { population: 5700, intersection: 100 };

/** The density counts from the published walking threshold, not one the project set. */
function publishedThreshold(
	{ config, outdated }: TopicInput,
	density: keyof typeof PUBLISHED_THRESHOLD
): boolean {
	const set =
		config.indicators?.overrides?.[`local_nh_${density}_density_meets_threshold`]?.threshold;
	const published = PUBLISHED_THRESHOLD[density];
	return !outdated && Number(set ?? published) === published;
}

/** A density map, with its benchmark where the figure beside it counts from that. */
const benchmarkOf = (
	input: TopicInput,
	density: keyof typeof PUBLISHED_THRESHOLD
): Partial<MeasureMap> => ({
	streets: true,
	benchmark: publishedThreshold(input, density) ? PUBLISHED_THRESHOLD[density] : undefined
});

function hundredMetreGrid({ aggregation: grid }: ProjectDraftConfig): boolean {
	switch (grid?.method) {
		case 'metric_regular':
			return (grid.grid_size_m ?? 100) === 100;
		case 'legacy_grid':
			return (grid.cell_size_m ?? 100) === 100;
		case 'raster_pixels':
			return grid.resample_m === 100;
		default:
			return !grid?.active_grid_name || grid.active_grid_name.endsWith('_100m');
	}
}

const weekdayTimetable = ({ sources }: ProjectDraftConfig): boolean =>
	(sources?.gtfs ?? []).every(({ params }) =>
		(params.service_days?.length
			? params.service_days
			: windowDays(params.time_window as TimeWindow | undefined)
		).every((day) => day !== 'saturday' && day !== 'sunday')
	);

/** The heat period for a reader: whole months by name where `months` allows it,
 *  otherwise its first and last day. */
export function heatPeriod(window: TopicInput['heatWindow'], months: boolean): string | undefined {
	if (window?.length !== 2) return undefined;
	const [first, last] = window.map((day) => new Date(`${day}T00:00:00Z`));
	if (Number.isNaN(first.getTime()) || Number.isNaN(last.getTime())) return undefined;
	const afterLast = new Date(last.getTime() + 86_400_000);
	const whole = months && first.getUTCDate() === 1 && afterLast.getUTCDate() === 1;
	return new Intl.DateTimeFormat(getLocale(), {
		year: 'numeric',
		month: 'long',
		...(whole ? {} : { day: 'numeric' }),
		timeZone: 'UTC'
	}).formatRange(first, last);
}

/** How the measures on the page are made, a sentence or two each. */
export function definitions(input: TopicInput, topics: readonly TopicView[]): string[] {
	const { config, heatWindow, outdated } = input;
	const measured = new Set(topics.flatMap(({ measures }) => measures.map(({ slug }) => slug)));
	const period = heatPeriod(heatWindow, false);
	const dense = measured.has(DENSITY) && publishedThreshold(input, 'population');
	const connected = measured.has(CONNECTIVITY) && publishedThreshold(input, 'intersection');
	return [
		!outdated && measured.size && hundredMetreGrid(config) && m.topic_measured_shares(),
		!outdated && measured.has(REGULAR) && weekdayTimetable(config) && m.topic_measured_interval(),
		measured.has(NEEDS) && m.topic_measured_needs(),
		dense && oneKilometre(config) && m.topic_measured_density(),
		connected && m.topic_measured_connectivity(),
		(dense || connected) && m.topic_measured_benchmarks(),
		measured.has(VEGETATION) &&
			!outdated &&
			m.topic_measured_vegetation({ ndvi: ndviLimit(config) }),
		measured.has(NDVI) && m.topic_measured_ndvi(),
		measured.has(TEMPERATURE) &&
			(period
				? m.topic_measured_surface_temperature_period({ period })
				: m.topic_measured_surface_temperature()),
		measured.has(HEAT) && m.topic_measured_heat()
	].filter((sentence) => typeof sentence === 'string');
}
