// What the city profile shows of a project's whole-city figures, and how its maps are
// classed and coloured.
import { Bus, Clock, Footprints, Sun, Trees } from '@lucide/svelte';
import type { Geometry } from 'geojson';
import type { Component } from 'svelte';
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import { featureCollectionBounds } from '#lib/components/map/bounds.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import { formatNumber } from '#lib/utils.js';

type Walk = CityFigure['walk'];

/** An access share's label at the walk it was scored with; 500 m, which its slug names,
 *  when that is unknown. A gradual score is not a share of residents, and says so. */
export const walkLabel =
	(message: (inputs: { distance: string }) => string) =>
	(walk?: Walk): string => {
		const distances = (walk?.distances_m ?? [500]).map((metres) =>
			formatNumber(metres, { style: 'unit', unit: 'meter' })
		);
		const label = message({
			distance: new Intl.ListFormat(getLocale(), { type: 'disjunction' }).format(distances)
		});
		return walk?.gradual ? m.profile_gradual_score({ label }) : label;
	};

/** The headline shares of residents, in the page's order. */
export const HEADLINES: readonly {
	slug: string;
	icon: Component;
	label: (walk?: Walk) => string;
}[] = [
	{
		slug: 'pop_pct_access_500m_pt_any_score',
		icon: Bus,
		label: walkLabel(m.profile_headline_any_stop)
	},
	{
		slug: 'pop_pct_access_500m_pt_gtfs_freq_20_score',
		icon: Clock,
		label: walkLabel(m.profile_headline_frequent_stop)
	},
	{
		slug: 'pop_pct_nh_population_density_meets_threshold',
		icon: Footprints,
		label: () => m.profile_headline_density()
	},
	{
		slug: 'pop_pct_access_500m_large_public_green_space_score',
		icon: Trees,
		label: walkLabel(m.profile_headline_green_space)
	},
	{
		slug: 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable',
		icon: Sun,
		label: () => m.profile_headline_heat()
	}
];

const FACTS: readonly { slug: string; label: () => string; unit?: string }[] = [
	{ slug: 'region_population', label: m.profile_fact_residents },
	{ slug: 'region_area_sqkm', label: m.profile_fact_area, unit: 'km²' },
	{ slug: 'pop_per_sqkm', label: m.profile_fact_density }
];

export type HeadlineRow = (typeof HEADLINES)[number] & { value: number; walk?: Walk };

/** `rows` that have a figure, each with its value and the walk behind it. */
export function withValues<Row extends { slug: string }>(
	rows: readonly Row[],
	figures: readonly CityFigure[]
): (Row & { value: number; walk?: Walk })[] {
	const bySlug = new Map(figures.map((figure) => [figure.slug, figure]));
	return rows.flatMap((row) => {
		const figure = bySlug.get(row.slug);
		return figure ? [{ ...row, value: figure.value, walk: figure.walk }] : [];
	});
}

/** The headlines the project has a figure for. */
export const headlineRows = (figures: readonly CityFigure[]): HeadlineRow[] =>
	withValues(HEADLINES, figures);

/** The city's facts the project has a figure for. */
export const factRows = (figures: readonly CityFigure[]) => withValues(FACTS, figures);

/** The figures the project shows: none of a metric that is off, and of a hidden one
 *  only the city's own facts. */
export function visibleFigures(
	metrics: readonly ProjectMetric[],
	figures: readonly CityFigure[]
): CityFigure[] {
	const display = new Map(
		metrics.flatMap((metric) => metric.grains.map((grain) => [grain.slug, metric.display]))
	);
	return figures.filter(({ slug }) => {
		const chosen = display.get(slug) ?? 'shown';
		return chosen === 'shown' || (chosen === 'hidden' && FACTS.some((fact) => fact.slug === slug));
	});
}

/** A share (0 to 100) to a tenth, as every share in the app (`formatHeadline`). */
export const share = (value: number): string =>
	formatNumber(value / 100, {
		style: 'percent',
		minimumFractionDigits: 1,
		maximumFractionDigits: 1
	});

/** Walking speed of every time on the page: 4.8 km/h. */
export const METRES_PER_MINUTE = 80;

/** A walk of `metres`, in minutes. */
export const minutes = (metres: number): string =>
	m.walk_minutes({
		minutes:
			metres < METRES_PER_MINUTE ? '<1' : formatNumber(Math.round(metres / METRES_PER_MINUTE))
	});

/** Why a place has no walk: the search, which went `horizon` metres, ended without one. */
export const noResult = (horizon: number): string =>
	m.profile_no_result({
		distance: formatNumber(horizon / 1000, {
			style: 'unit',
			unit: 'kilometer',
			maximumFractionDigits: 2
		})
	});

/** Class breaks of every walking map, in minutes, and the bands they make. */
export const MINUTE_BREAKS = [5, 10, 15, 20, 25];
export const MINUTE_BANDS = ['<5', '5–10', '10–15', '15–20', '20–25', '≥25'];

/** The bands' colours, near to far: Viridis from a quarter up (its darkest end is lost
 *  on the dark basemap). Lightness only rises, and neighbours stay apart under every
 *  kind of colour blindness. */
export const MINUTE_RAMP = ['#3b528b', '#2a788e', '#1e9c89', '#44bf70', '#9bd93c', '#fde725'];

/** Class breaks of the walkability map, 0 being the city's average, and their colours:
 *  orange below it, blue above. */
export const WALK_BREAKS = [-3, -1.5, 0, 1.5, 3];
export const WALK_RAMP = ['#a8500a', '#dd8420', '#f6c883', '#b5cdea', '#6c9bd2', '#3a62a8'];

/** The heat vulnerability classes, 1 to 5: the breaks between them, and their colours,
 *  darkest for the most vulnerable. `topics.test.ts` checks every ramp here, for
 *  colour-blind readers too, against its neighbours and both basemaps. */
export const HEAT_BREAKS = [1.5, 2.5, 3.5, 4.5];
export const HEAT_RAMP = ['#fbdc8f', '#f7a94f', '#e86f45', '#c03a55', '#96296d'];

/** The maps' neutral ink per theme: MapLibre cannot read the app's tokens. The grey of
 *  a square with no result matches no band, colour-blind or not, nor the basemap; the pin's halo keeps
 *  it apart from every band. */
export const MAP_INK = {
	light: { noResult: '#a4a7ad', outline: '#334155', pin: '#0f172a', pinHalo: '#ffffff' },
	dark: { noResult: '#5e5e5e', outline: '#e2e8f0', pin: '#f8fafc', pinHalo: '#0f172a' }
} as const;

/** The half of the hero map the address card stands in: the one without the pin, when
 *  the map frames the whole region. */
export function cardSide(
	region: Geometry | null,
	pin: { lon: number; lat: number } | null
): 'left' | 'right' {
	const bounds =
		region &&
		featureCollectionBounds({
			type: 'FeatureCollection',
			features: [{ type: 'Feature', geometry: region, properties: {} }]
		});
	return pin && bounds && pin.lon < (bounds[0] + bounds[2]) / 2 ? 'right' : 'left';
}
