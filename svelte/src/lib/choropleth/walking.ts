// The walking distance to a destination: the classes its map is painted in, the bars
// its small chart is counted in, and how the bars add up to the classes. Metres in,
// kilometres only where a limit is written.
import { scaleColours, WALKING_LIMITS_M } from '#lib/colours/index.js';
import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';
import type { ClassTally } from './legend';
import type { ChoroplethScale } from './scale';

const BAR_M = 125;

/** Where the classes and the bars end: the last limit, or the search if it stops first. */
const endOf = (horizon: number): number => Math.min(horizon, WALKING_LIMITS_M.at(-1)!);

/** The classes of a walk searched up to `horizon`; the last holds every longer walk.
 *  Near is the dark end, and a class keeps its colour when a short search leaves out
 *  the ones after it. */
export function walkingScale(horizon: number): ChoroplethScale {
	const end = endOf(horizon);
	const breaks = WALKING_LIMITS_M.filter((limit) => limit <= end);
	const colours = scaleColours('access', WALKING_LIMITS_M.length + 1, true);
	return {
		breaks,
		colors: [...colours.slice(0, breaks.length), colours.at(-1)!],
		min: 0,
		max: end,
		open: 'above'
	};
}

/** The rasters a map draws: its values, and under them the squares without a result, whose
 *  walk is past the search, in the last class's colour. A card pinned on one of those is
 *  looked up again among them, by `slot`. */
export const mapRasters = (
	value: string | null,
	none: string | null | undefined,
	scale: ChoroplethScale
) =>
	[
		{
			url: none,
			slot: 'no-result',
			scale: { ...scale, breaks: [], colors: scale.colors.slice(-1) }
		},
		{ url: value, slot: 'result', scale }
	].flatMap(({ url, ...raster }) => (url ? [{ url, ...raster }] : []));

/** The limits between the chart's bars. Every limit of `walkingScale` is one of them. */
export function walkingBars(horizon: number): number[] {
	const end = endOf(horizon);
	const inside = Math.ceil(end / BAR_M) - 1;
	return [...Array.from({ length: inside }, (_, i) => (i + 1) * BAR_M), end];
}

/** `tally` added up to the classes between `breaks`; null when one of them is not a
 *  limit it was counted at. */
export function foldClasses(tally: ClassTally, breaks: readonly number[]): ClassTally | null {
	const ends = breaks.map((stop) => tally.breaks.indexOf(stop) + 1);
	if (ends.includes(0)) return null;
	const fold = (counts: readonly number[]) =>
		[...ends, counts.length].map((end, index) =>
			counts.slice(ends[index - 1] ?? 0, end).reduce((sum, n) => sum + n, 0)
		);
	return {
		breaks,
		cells: fold(tally.cells),
		population: tally.population && fold(tally.population)
	};
}

/** A limit as a scale in km writes it: 0.25, 1.5, 2. */
export const kilometres = (metres: number): string => formatNumber(metres / 1000);

/** The same with its unit, to end a range: 0.25 km. */
export const kilometresText = (metres: number): string =>
	formatNumber(metres / 1000, { style: 'unit', unit: 'kilometer' });

const distanceText = (metres: number, digits: number): string =>
	Math.round(metres) < 1000
		? formatNumber(Math.round(metres), { style: 'unit', unit: 'meter' })
		: formatNumber(metres / 1000, {
				style: 'unit',
				unit: 'kilometer',
				maximumFractionDigits: digits
			});

/** A measured walk, no finer than it is known: 350 m, 1.4 km. */
export const walkingText = (metres: number): string => distanceText(metres, 1);

/** A distance someone set, such as how far a walk is searched, to the metre: 700 m, 1.25 km. */
export const exactDistance = (metres: number): string => distanceText(metres, 3);

/** How a walk searched up to `horizon` reads; a longer one was not found, only not
 *  within it: "More than 2 km". */
export const walkReading =
	(horizon: number) =>
	(metres: number): string =>
		metres > horizon
			? m.access_more_than({ distance: exactDistance(horizon) })
			: walkingText(metres);

/** What the legend says of a map of the walk to `destination`, searched up to `horizon_m`. */
export function walkingLegend({
	destination,
	horizon_m
}: {
	destination: string;
	horizon_m: number;
}) {
	const limit = walkingScale(horizon_m).breaks.at(-1)!;
	const horizon = exactDistance(horizon_m);
	return {
		title: m.access_legend_distance(),
		fullName: m.access_chart_title({ destination }),
		about: { summary: m.access_about_distance({ horizon }) },
		/** What its last class leaves unsaid. */
		notes: limit < horizon_m ? [m.access_note_beyond({ limit: kilometres(limit), horizon })] : [],
		format: kilometres,
		formatUnit: kilometresText
	};
}
