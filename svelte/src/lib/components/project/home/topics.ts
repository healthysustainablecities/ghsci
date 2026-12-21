// The four topics under the city profile's first screen: what each states, the map
// beside it, and how its figures are measured. A figure the project has not computed,
// or hides, takes its row, and everything said only about it, with it.
import type { CityFigure } from '#lib/api/citySummary.js';
import { windowDays, type TimeWindow } from '#lib/api/gtfs.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { formatNumber } from '#lib/utils.js';
import {
	HEAT_BREAKS,
	HEAT_RAMP,
	METRES_PER_MINUTE,
	MINUTE_BANDS,
	MINUTE_BREAKS,
	MINUTE_RAMP,
	share,
	visibleFigures,
	WALK_BREAKS,
	WALK_RAMP,
	withValues
} from './profile.js';

export type TopicMap = {
	/** Where its raster comes from: a destination's access view, or a grid result. */
	source: { access: string } | { grid: string };
	/** The published metric it draws, which its Analysis link opens. */
	metric: string;
	title: string;
	subtitle: string;
	alt: (name: string) => string;
	/** Class breaks in the raster's unit; one colour and one name more than breaks. */
	breaks: number[];
	ramp: string[];
	bands: string[];
};

/** One topic as a project shows it. */
export type TopicView = {
	id: string;
	title: string;
	intro: string;
	figures: { slug: string; label: string; text: string }[];
	map: TopicMap | null;
	/** The metric the Analysis link opens; null opens Analysis as it is. */
	metric: string | null;
	/** The definition panel, a paragraph each. */
	definition: string[];
	/** What the footer credits for it. */
	sources: string[];
};

export type TopicInput = {
	metrics: readonly ProjectMetric[];
	/** The city summary's figures, before the project's display choices. */
	figures: readonly CityFigure[];
	/** First and last day of the surface-temperature period. */
	heatWindow: readonly string[] | null;
	config: ProjectDraftConfig;
};

type Context = TopicInput & {
	/** The topic draws or states one of these. */
	has: (...slugs: string[]) => boolean;
	/** The results count timetable stops. */
	gtfs: boolean;
};

type Topic = {
	id: string;
	title: () => string;
	intro: () => string;
	figures: {
		slug: string;
		label: (heatWindow: TopicInput['heatWindow']) => string;
		text?: (value: number) => string;
	}[];
	/** Undefined: these results have no such map. */
	map: (context: Context) => TopicMap | undefined;
	/** Sentences, a paragraph per list; an absent one is false. */
	definition: (context: Context) => (string | false)[][];
	sources: (context: Context) => (string | false)[];
};

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const CONNECTIVITY = 'pop_pct_nh_intersection_density_meets_threshold';
const EVERY_20 = 'pop_pct_access_500m_pt_gtfs_freq_20_score';
const EVERY_30 = 'pop_pct_access_500m_pt_gtfs_freq_30_score';
const GREEN_SPACE = 'pop_pct_access_500m_large_public_green_space_score';
const OPEN_SPACE = 'pop_pct_access_500m_public_open_space_any_score';
const VEGETATION = 'green_cover_pct';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const SURFACE_TEMPERATURE = 'pop_urban_heat_land_surface_temp_c';

/** A walking map: minutes to the nearest `key`, in the page's bands. */
const walkMap = (
	key: string,
	metric: string,
	title: string,
	alt: (input: { name: string }) => string
): TopicMap => ({
	source: { access: key },
	metric,
	title,
	subtitle: m.topic_minutes(),
	alt: (name) => alt({ name }),
	breaks: MINUTE_BREAKS.map((minute) => minute * METRES_PER_MINUTE),
	ramp: MINUTE_RAMP,
	bands: MINUTE_BANDS
});

function walkBands(): string[] {
	const text = WALK_BREAKS.map((at) => formatNumber(at).replace('-', '−'));
	return [
		`<${text[0]}`,
		...text.slice(1).map((to, index) => m.topic_class_range({ from: text[index], to })),
		`≥${text.at(-1)}`
	];
}

// --- settings a definition states -------------------------------------------------
// Each sentence below holds for the published method. Where the project sets it
// otherwise, the sentence is left out rather than said wrongly.
// ponytail: read from the settings, as no response carries a result's parameters; they
// can have changed since the run (the page then says the results are out of date).

const override = (config: ProjectDraftConfig, slug: string, param: string) =>
	config.indicators?.overrides?.[slug]?.[param];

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

/** The vegetation index from which land counts as green. */
const greenFrom = ({ green_space }: ProjectDraftConfig) => ({
	ndvi: formatNumber(green_space?.ndvi_threshold ?? 0.2)
});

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

// --- the topics -------------------------------------------------------------------

export const TOPICS: readonly Topic[] = [
	{
		id: 'walkability',
		title: m.topic_walkability_title,
		intro: m.topic_walkability_intro,
		figures: [
			{ slug: DENSITY, label: () => m.topic_figure_density() },
			{ slug: CONNECTIVITY, label: () => m.topic_figure_connectivity() },
			{
				slug: 'pop_pct_access_500m_fresh_food_market_score',
				label: () => m.topic_figure_fresh_food()
			},
			{
				slug: 'pop_pct_access_500m_convenience_score',
				label: () => m.topic_figure_convenience()
			}
		],
		map: ({ config }) =>
			// Its classes stand around this city's average, which another reference is not.
			(override(config, 'sp_walkability_index', 'reference') ?? 'within_city') === 'within_city'
				? {
						source: { grid: 'local_walkability' },
						metric: 'sp_walkability_index',
						title: m.topic_walkability_map(),
						subtitle: m.topic_walkability_map_subtitle(),
						alt: (name) => m.topic_walkability_alt({ name }),
						breaks: WALK_BREAKS,
						ramp: WALK_RAMP,
						bands: walkBands()
					}
				: undefined,
		definition: ({ has, config }) => [
			[
				has(DENSITY) &&
					Number(override(config, 'sp_local_nh_avg_pop_density', 'density_buffer_m') ?? 1000) ===
						1000 &&
					m.topic_measured_density(),
				has(CONNECTIVITY) && m.topic_measured_connectivity(),
				has(DENSITY, CONNECTIVITY) && m.topic_measured_benchmarks()
			],
			[hundredMetreGrid(config) && m.topic_measured_shares()],
			[m.topic_sources_walkability()]
		],
		sources: ({ has }) => [
			m.profile_source_osm(),
			has(DENSITY, CONNECTIVITY) && m.profile_source_walking()
		]
	},
	{
		id: 'transport',
		title: m.topic_transport_title,
		intro: m.topic_transport_intro,
		figures: [
			{ slug: 'pop_pct_access_500m_pt_any_score', label: () => m.topic_figure_any_stop() },
			{ slug: EVERY_20, label: () => m.topic_figure_every_20() },
			{ slug: EVERY_30, label: () => m.topic_figure_every_30() }
		],
		map: ({ gtfs }) =>
			gtfs
				? walkMap(
						'pt_gtfs_freq_20',
						'sp_access_pt_gtfs_freq_20_score',
						m.topic_frequent_stop_map(),
						m.topic_frequent_stop_alt
					)
				: walkMap('pt_any', 'sp_access_pt_any_score', m.topic_any_stop_map(), m.topic_any_stop_alt),
		definition: ({ has, gtfs, config }) => [
			[has(EVERY_20, EVERY_30) && weekdayTimetable(config) && m.topic_measured_interval()],
			// "Any stop" counts timetable stops too, wherever there is a timetable.
			[gtfs ? m.topic_sources_transport() : m.topic_sources_osm()]
		],
		sources: ({ gtfs }) => [m.profile_source_osm(), gtfs && m.profile_source_gtfs()]
	},
	{
		id: 'green',
		title: m.topic_green_title,
		intro: m.topic_green_intro,
		figures: [
			{ slug: GREEN_SPACE, label: () => m.topic_figure_green_space() },
			{
				slug: OPEN_SPACE,
				label: () => m.topic_figure_open_space()
			},
			{ slug: VEGETATION, label: () => m.topic_figure_vegetation() }
		],
		map: ({ has }) =>
			has(GREEN_SPACE)
				? walkMap(
						'large_public_green_space',
						'sp_access_large_public_green_space_score',
						m.topic_green_space_map(),
						m.topic_green_space_alt
					)
				: has(OPEN_SPACE)
					? walkMap(
							'public_open_space_any',
							'sp_access_public_open_space_any_score',
							m.topic_open_space_map(),
							m.topic_open_space_alt
						)
					: undefined,
		definition: ({ has, config }) => [
			[has(GREEN_SPACE) && m.topic_measured_green_space(greenFrom(config))],
			[has(VEGETATION) && m.topic_measured_vegetation(greenFrom(config))],
			[has(GREEN_SPACE, VEGETATION) ? m.topic_sources_green() : m.topic_sources_osm()]
		],
		sources: ({ has }) => [
			m.profile_source_osm(),
			has(GREEN_SPACE, VEGETATION) && m.profile_source_sentinel()
		]
	},
	{
		id: 'heat',
		title: m.topic_heat_title,
		intro: m.topic_heat_intro,
		figures: [
			{ slug: HEAT, label: () => m.topic_figure_heat() },
			{
				slug: SURFACE_TEMPERATURE,
				label: (window) => {
					const period = heatPeriod(window, true);
					return period
						? m.topic_figure_surface_temperature_period({ period })
						: m.topic_figure_surface_temperature();
				},
				text: (value) =>
					m.raster_unit_celsius({
						value: formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
					})
			}
		],
		map: () => ({
			source: { grid: 'urban_heat_guhvi_class' },
			metric: 'urban_heat_guhvi_class',
			title: m.topic_heat_map(),
			subtitle: m.topic_heat_map_subtitle(),
			alt: (name) => m.topic_heat_alt({ name }),
			breaks: HEAT_BREAKS,
			ramp: HEAT_RAMP,
			bands: HEAT_RAMP.map((_, index) => formatNumber(index + 1))
		}),
		definition: ({ has, heatWindow, config }) => {
			const period = heatPeriod(heatWindow, false);
			return [
				[m.topic_measured_heat()],
				[
					has(SURFACE_TEMPERATURE) &&
						(period
							? m.topic_measured_surface_temperature_period({ period })
							: m.topic_measured_surface_temperature())
				],
				[(config.urban_heat?.method ?? 'legacy_ee') === 'legacy_ee' && m.topic_sources_heat()]
			];
		},
		// What both methods read (`HEAT_METHOD_DATASETS`), then the open one's own.
		sources: ({ config }) => [
			m.profile_source_sentinel(),
			m.profile_source_landsat(),
			m.profile_source_modis(),
			m.profile_source_worldpop(),
			m.profile_source_lcz(),
			m.profile_source_shdi(),
			config.urban_heat?.method === 'legacy_open' && m.profile_source_grdi(),
			m.profile_source_heat_index()
		]
	}
];

const stated = (parts: (string | false)[]) => parts.filter((part) => part !== false);

/** The topics a project shows: those with a figure left. A map whose metric the project
 *  hides or switches off is not shown either. */
export function topicViews(input: TopicInput): TopicView[] {
	const { metrics } = input;
	const visible = visibleFigures(metrics, input.figures);
	const gtfs = input.figures.some((figure) => figure.slug.includes('_pt_gtfs_'));
	return TOPICS.flatMap((topic) => {
		const figures = withValues(topic.figures, visible);
		if (!figures.length) return [];
		const context: Context = {
			...input,
			gtfs,
			has: (...slugs) => figures.some((figure) => slugs.includes(figure.slug))
		};
		const drawn = topic.map(context);
		const listed = metrics.find((metric) => metric.key === drawn?.metric)?.display ?? 'shown';
		const map = drawn && listed === 'shown' ? drawn : null;
		return [
			{
				id: topic.id,
				title: topic.title(),
				intro: topic.intro(),
				figures: figures.map(({ slug, label, value, text = share }) => ({
					slug,
					label: label(input.heatWindow),
					text: text(value)
				})),
				map,
				metric:
					map?.metric ??
					metrics.find((metric) => metric.grains.some((grain) => grain.slug === figures[0].slug))
						?.key ??
					null,
				definition: topic
					.definition(context)
					.map((sentences) => stated(sentences).join(' '))
					.filter(Boolean),
				sources: stated([
					...topic.sources(context),
					// Every `pop_` figure weights by residents.
					figures.some(({ slug }) => slug.startsWith('pop_')) && m.profile_source_population()
				])
			}
		];
	});
}

/** The footer's credits: each source of the topics shown, once. */
export const sourcesLine = (topics: readonly TopicView[]): string =>
	[...new Set(topics.flatMap((topic) => topic.sources))].join(' · ');
