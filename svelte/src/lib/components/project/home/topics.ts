// The topics of the city profile: what each measures, how a measure reads, and the map
// that goes with it. A measure the project hides is absent; one it shows but has not
// computed says so.
import {
	Bus,
	Clock,
	Coffee,
	Croissant,
	Footprints,
	Hamburger,
	Leaf,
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
import { choroplethScale, DEFAULT_CLASSIFICATION, PERCENT_BREAKS } from '#lib/choropleth/index.js';
import { scaleColours, type ScaleName } from '#lib/colours/index.js';
import { benchmarkMark } from '#lib/components/layers/benchmark.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { formatNumber } from '#lib/utils.js';
import { distance, share, visibleFigures } from './profile.js';
import type { MapFrame } from './profileMap.js';

export type MeasureMap = {
	/** Where its raster comes from: a destination's access view, a grid result, or an
	 *  input layer of the map. */
	source: { access: string } | { grid: string } | { layer: string };
	title: string;
	/** Class breaks in the raster's unit; null: the city's own quantiles, which are the
	 *  classes Analysis and the PDF report give the same values. */
	breaks: readonly number[] | null;
	scale: ScaleName;
	/** A low value is the scale's dark end: near is better served. */
	reversed?: boolean;
	/** The value the legend marks as the benchmark. */
	benchmark?: number;
	/** The classes' names, where they are not their breaks. */
	bands?: string[];
	/** A break as the legend writes it. */
	format?: (value: number) => string;
	/** The decimals its breaks are written with, at least. */
	digits?: number;
	/** Drawn from the streets' sample points: a square without one has no colour. */
	streets?: boolean;
};

export type Measure = {
	slug: string;
	/** The published metric its Analysis link opens; null where none is known. */
	metric: string | null;
	icon: Component;
	name: string;
	/** The figure as written; null when it has not been measured. */
	text: string | null;
	/** Of 100 residents, how many: what the dots draw. Null for any other figure. */
	residents: number | null;
	/** What the figure says, after it. */
	statement: string;
	note: string;
	map: MeasureMap | null;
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
	/** The figure is not a share of residents: how it is written. */
	text?: (value: number) => string;
	/** The figure is a gradual score, not a share. */
	score?: (walk: Walk) => boolean;
	statement: (input: TopicInput, walk: Walk) => string;
	note?: (input: TopicInput) => string;
	map: (walk: Walk, input: TopicInput) => MeasureMap;
};

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const REGULAR = 'pop_pct_access_500m_pt_gtfs_freq_20_score';
const LARGE_GREEN = 'pop_pct_access_500m_large_public_green_space_score';
const VEGETATION = 'green_cover_pct';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const TEMPERATURE = 'pop_urban_heat_land_surface_temp_c';

/** The walk of an access share; 500 m, which its slug names, when that is unknown. */
const distancesOf = (walk: Walk): number[] =>
	walk?.distances_m?.length ? walk.distances_m : [500];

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
		score: (walk) => !!walk?.gradual,
		statement: (_, walk) => {
			const within = new Intl.ListFormat(getLocale(), { type: 'disjunction' }).format(
				distancesOf(walk).map(distance)
			);
			const words = { place: place(), distance: within };
			return walk?.gradual ? m.measure_walk_gradual(words) : m.measure_walk_statement(words);
		},
		map: (walk) => {
			// The first class ends where the share's walk does. A square shows the median
			// walk of its street points, so the two do not count the same.
			const near = Math.min(...distancesOf(walk));
			return {
				source: { access: key },
				title: m.measure_walk_map({ place: place() }),
				breaks: [near, 2 * near, 3 * near],
				scale: 'access',
				reversed: true,
				format: distance,
				streets: true
			};
		}
	};
}

const gridMap = (
	grid: string,
	title: () => string,
	breaks: readonly number[] | null,
	scale: ScaleName,
	more: (input: TopicInput) => Partial<MeasureMap> = () => ({})
): Row['map'] => {
	return (_, input) => ({ source: { grid }, title: title(), breaks, scale, ...more(input) });
};

const TOPICS: readonly { id: string; title: () => string; icon: Component; rows: Row[] }[] = [
	{
		id: 'access',
		title: m.topic_access,
		icon: MapPin,
		rows: [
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
			),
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
			),
			walkTo('public_open_space_any', Trees, m.measure_any_open_space, m.place_any_open_space),
			walkTo(
				'public_open_space_large',
				TreeDeciduous,
				m.measure_large_open_space,
				m.place_large_open_space,
				m.measure_large_open_space_note
			)
		]
	},
	{
		id: 'eating',
		title: m.topic_eating,
		icon: Utensils,
		rows: [
			walkTo('restaurant', Utensils, m.measure_restaurant, m.place_restaurant),
			walkTo('cafe', Coffee, m.measure_cafe, m.place_cafe),
			walkTo('fast_food', Hamburger, m.measure_fast_food, m.place_fast_food),
			walkTo('bar', Wine, m.measure_bar, m.place_bar),
			walkTo('pub', Beer, m.measure_pub, m.place_pub),
			walkTo('food_court', Croissant, m.measure_food_court, m.place_food_court)
		]
	},
	{
		id: 'walkability',
		title: m.topic_walkability,
		icon: Footprints,
		rows: [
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
				map: gridMap(
					'local_nh_population_density',
					m.measure_density_map,
					null,
					'amount',
					(input) => benchmarkOf(input, 'population')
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
					null,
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
			walkTo(
				'large_public_green_space',
				Trees,
				m.measure_large_green,
				m.place_large_green,
				m.measure_large_green_note
			),
			{
				slug: VEGETATION,
				icon: Leaf,
				name: m.measure_vegetation,
				text: share,
				statement: () => m.measure_vegetation_statement(),
				map: gridMap('grid_green_cover_pct', m.measure_vegetation_map, PERCENT_BREAKS, 'vegetation')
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
					breaks: null,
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
				map: gridMap(
					'urban_heat_guhvi_class',
					m.measure_heat_map,
					[1.5, 2.5, 3.5, 4.5],
					'heat',
					() => ({ bands: ['1', '2', '3', '4', '5'] })
				)
			}
		]
	}
];

/** The topics a project shows, each with the measures it does not hide; none of either
 *  that it neither lists nor has a figure of. */
export function topicViews(input: TopicInput): TopicView[] {
	const figures = new Map(
		visibleFigures(input.metrics, input.figures).map((figure) => [figure.slug, figure])
	);
	return TOPICS.flatMap(({ id, title, icon, rows }) => {
		const measures = rows.flatMap((row): Measure[] => {
			const figure = figures.get(row.slug);
			const metric = input.metrics.find(({ grains }) =>
				grains.some((grain) => grain.slug === row.slug)
			);
			if (!figure && metric?.display !== 'shown') return [];
			const { slug, icon, name } = row;
			const known = { slug, icon, name: name(), metric: metric?.key ?? null };
			if (!figure)
				return [
					{
						...known,
						text: null,
						residents: null,
						statement: m.measure_none_statement({ name: name() }),
						note: '',
						map: null
					}
				];
			const { value, walk } = figure;
			return [
				{
					...known,
					text: (row.text ?? share)(value),
					residents: row.text || row.score?.(walk) ? null : value,
					statement: row.statement(input, walk),
					note: row.note?.(input) ?? '',
					map: row.map(walk, input)
				}
			];
		});
		return measures.length ? [{ id, title: title(), icon, measures }] : [];
	});
}

type Classes = Pick<MapFrame, 'breaks' | 'ramp' | 'beyond' | 'bands' | 'mark'>;

/** The classes of `map` over a raster whose sorted sample of values is `sample`: null
 *  while a map classed by its own values waits for them. None starts past `horizon`,
 *  where the search for a walk ended. */
export function classesOf(
	map: MeasureMap,
	sample: number[] | undefined,
	horizon: number | null = null
): Classes | null {
	if (!map.breaks) return sample?.length ? ownClasses(map, sample) : null;
	const breaks = map.breaks.filter((at, index) => index === 0 || horizon === null || at < horizon);
	// From the map's own count of classes, so that one keeps its colour when the search ended
	// before the farthest. A walk past the search is a class too: the last.
	const classes = map.breaks.length + ('access' in map.source ? 2 : 1);
	const colours = scaleColours(map.scale, classes, map.reversed);
	return {
		breaks,
		ramp: colours.slice(0, breaks.length + 1),
		beyond: colours[classes - 1],
		bands: map.bands ?? bandsOf(breaks, map.format ?? formatNumber),
		mark: null
	};
}

const bandsOf = (breaks: number[], format: (value: number) => string): string[] => [
	...breaks.map((at) => `<${format(at)}`),
	`≥${format(breaks[breaks.length - 1])}`
];

function ownClasses(map: MeasureMap, sample: number[]): Classes {
	const { classes } = DEFAULT_CLASSIFICATION;
	const { breaks, colors, min, max } = choroplethScale(
		sample,
		DEFAULT_CLASSIFICATION,
		scaleColours(map.scale, classes, map.reversed)
	);
	const format = distinctly(breaks, map.digits);
	return {
		breaks,
		ramp: colors,
		beyond: colors[colors.length - 1],
		bands: breaks.length ? bandsOf(breaks, format) : [format(min)],
		mark: map.benchmark === undefined ? null : benchmarkMark(map.benchmark, { breaks, min, max })
	};
}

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
	const measured = new Set(
		topics.flatMap(({ measures }) => measures.filter(({ text }) => text).map(({ slug }) => slug))
	);
	const ndvi = formatNumber(config.green_space?.ndvi_threshold ?? 0.2);
	const period = heatPeriod(heatWindow, false);
	const dense = measured.has(DENSITY) && publishedThreshold(input, 'population');
	const connected = measured.has(CONNECTIVITY) && publishedThreshold(input, 'intersection');
	return [
		!outdated && measured.size && hundredMetreGrid(config) && m.topic_measured_shares(),
		!outdated && measured.has(REGULAR) && weekdayTimetable(config) && m.topic_measured_interval(),
		dense && oneKilometre(config) && m.topic_measured_density(),
		connected && m.topic_measured_connectivity(),
		(dense || connected) && m.topic_measured_benchmarks(),
		measured.has(LARGE_GREEN) && !outdated && m.topic_measured_green_space({ ndvi }),
		measured.has(VEGETATION) && !outdated && m.topic_measured_vegetation({ ndvi }),
		measured.has(TEMPERATURE) &&
			(period
				? m.topic_measured_surface_temperature_period({ period })
				: m.topic_measured_surface_temperature()),
		measured.has(HEAT) && m.topic_measured_heat()
	].filter((sentence) => typeof sentence === 'string');
}
