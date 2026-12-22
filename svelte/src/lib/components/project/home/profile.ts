// What the city profile shows of a project's whole-city figures, and the colours of
// its map.
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';

/** The city's own facts, which a hidden metric keeps. */
const FACTS: readonly { slug: string; text: (value: number) => string }[] = [
	{
		slug: 'region_population',
		text: (value) =>
			m.profile_residents({ residents: formatNumber(value, { maximumSignificantDigits: 3 }) })
	},
	{
		slug: 'region_area_sqkm',
		text: (value) => `${formatNumber(value, { maximumFractionDigits: value >= 10 ? 0 : 2 })} km²`
	}
];

/** The city's facts the project has a figure for, as the profile words them. */
export const factTexts = (figures: readonly CityFigure[]): string[] =>
	FACTS.flatMap(({ slug, text }) => {
		const figure = figures.find((one) => one.slug === slug);
		return figure ? [text(figure.value)] : [];
	});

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

/** A share (0 to 100) as a whole percentage; to a tenth next to none and to all, which
 *  it must not be rounded to. */
export const share = (value: number): string =>
	formatNumber(value / 100, {
		style: 'percent',
		maximumFractionDigits: (value > 0 && value < 1) || (value > 99 && value < 100) ? 1 : 0
	});

/** Metres walked in a minute, for every time on the page: 4.8 km/h. */
const METRES_PER_MINUTE = 80;

/** A walk of `metres`, in minutes. */
export const minutes = (metres: number): string =>
	m.walk_minutes({
		minutes:
			metres < METRES_PER_MINUTE ? '<1' : formatNumber(Math.round(metres / METRES_PER_MINUTE))
	});

/** A distance as a reader says it: 500 m, 1.5 km. */
export const distance = (metres: number): string =>
	metres < 1000
		? formatNumber(metres, { style: 'unit', unit: 'meter' })
		: formatNumber(metres / 1000, {
				style: 'unit',
				unit: 'kilometer',
				maximumFractionDigits: 2
			});

/** The classes of a walking map, near to far: Viridis from a quarter up (its darkest
 *  end is lost on the dark basemap). `topics.test.ts` checks every ramp here, for
 *  colour-blind readers too, against its neighbours and both basemaps. */
export const WALK_RAMP = ['#3b528b', '#21908d', '#5dc963', '#fde725'];

/** Two classes under a benchmark, orange, and three from it up, blue. */
export const BENCHMARK_RAMP = ['#a8500a', '#f6c883', '#b5cdea', '#6c9bd2', '#3a62a8'];

/** Vegetation cover, little to much. */
export const GREEN_RAMP = ['#cfe37f', '#9fcb62', '#62a84f', '#2d7f40', '#1c5e34'];

/** Heat, least to most. */
export const HEAT_RAMP = ['#fbdc8f', '#f7a94f', '#e86f45', '#c03a55', '#96296d'];

/** The map's neutral ink per theme: MapLibre cannot read the app's tokens. The grey of
 *  a square with no result matches no class, colour-blind or not, nor the basemap; the
 *  pin's halo keeps it apart from every class. */
export const MAP_INK = {
	light: { noResult: '#a4a7ad', outline: '#334155', pin: '#0f172a', pinHalo: '#ffffff' },
	dark: { noResult: '#5e5e5e', outline: '#e2e8f0', pin: '#f8fafc', pinHalo: '#0f172a' }
} as const;
