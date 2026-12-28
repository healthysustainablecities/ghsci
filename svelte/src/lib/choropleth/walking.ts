// The walking distance to a destination: the classes its map is painted in, the bars
// its small chart is counted in, and how the bars add up to the classes. Metres in,
// kilometres only where a limit is written.
import { scaleColours, WALKING_LIMITS_M } from '#lib/colours/index.js';
import { access_more_than } from '#lib/paraglide/messages.js';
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
		metres > horizon ? access_more_than({ distance: exactDistance(horizon) }) : walkingText(metres);
