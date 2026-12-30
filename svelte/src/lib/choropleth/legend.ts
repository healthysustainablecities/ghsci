// The legend's classes: one row per colour of a `ChoroplethScale`, the range it
// spans and, once counted (`format=classes`), its cells and its shares of the squares
// and of the people; and the limits written under its bar. Pure, like the scale: the
// legend component only lays them out.
import { formatNumber } from '#lib/utils.js';
import type { ChoroplethScale } from './scale';

/** Each class's cells and people, for the breaks they were counted at. */
export interface ClassTally {
	breaks: readonly number[];
	cells: readonly number[];
	population: readonly number[] | null;
}

interface LegendClass {
	color: string;
	/** The range the class spans: from its lower break (inclusive, as the map's
	 *  `step` paints it) to the next, or to the scale's ends. On whole numbers it
	 *  ends at the last value it holds: the class from 1 up to a break at 2 is 1. */
	low: number;
	high: number;
	/** An end class that also holds what lies past the scale's limit on that side. */
	open?: 'below' | 'above';
	/** Null until counted, or when the counts are for other breaks. */
	cells: number | null;
	/** The class's share of the cells (0–1); null with none to share. */
	squares: number | null;
	/** The class's share of the people (0–1); null with no people to share. */
	share: number | null;
}

export const sameBreaks = (a: readonly number[], b: readonly number[]): boolean =>
	a.length === b.length && a.every((stop, index) => stop === b[index]);

/** The scale's classes, low to high, with `tally` when it counts these breaks. */
export function legendClasses(scale: ChoroplethScale, tally: ClassTally | null): LegendClass[] {
	const counted = tally && sameBreaks(tally.breaks, scale.breaks) ? tally : null;
	const cells = counted?.cells.reduce((sum, n) => sum + n, 0) ?? 0;
	const people = counted?.population?.reduce((sum, n) => sum + n, 0) ?? 0;
	const last = scale.colors.length - 1;
	// Adding zero turns minus zero, which would be written "-0", into zero.
	const lowest = (value: number) => (scale.whole ? Math.ceil(value) + 0 : value);
	return scale.colors.map((color, index) => ({
		color,
		low: lowest(index === 0 ? scale.min : scale.breaks[index - 1]),
		high:
			index < last
				? lowest(scale.breaks[index]) - (scale.whole ? 1 : 0)
				: scale.whole
					? Math.floor(scale.max)
					: scale.max,
		...(scale.open === 'both' && last > 0 && index === 0 && { open: 'below' as const }),
		...(scale.open && last > 0 && index === last && { open: 'above' as const }),
		cells: counted?.cells[index] ?? null,
		squares: counted && cells > 0 ? counted.cells[index] / cells : null,
		share: counted?.population && people > 0 ? counted.population[index] / people : null
	}));
}

/** What the legend can say of how its classes were cut, or null where neither holds, or
 *  where each class is one whole value and there is nothing to explain. */
export function legendRule({
	breaks,
	min,
	max,
	method,
	uneven,
	whole
}: ChoroplethScale): { method: 'quantile' } | { method: 'equal'; step: number } | null {
	if (!method || breaks.length === 0) return null;
	if (method === 'quantile') return uneven ? null : { method };
	const edges = [min, ...breaks, max];
	const step = edges[1] - min;
	const even = edges.slice(1).every((edge, i) => Math.abs(edge - edges[i] - step) < step / 1e6);
	return even && !(whole && step === 1) ? { method, step } : null;
}

/** What is written under the legend's bar; `at` is counted in classes along it. */
interface LegendLimit {
	at: number;
	text: string;
}

// The bar's length and the least room between two limits, in ems of their text
// (`text-2xs`): the legend is 15rem wide, with 0.625rem of padding each side.
const BAR_EM = 13.7 / 0.6875;
const GAP_EM = 0.3;
const widthOf = (text: string) =>
	[...text].reduce((sum, char) => sum + (/[.,\s]/.test(char) ? 0.3 : 0.63), 0);

/** Each limit under its joint and at both ends, an open end as what lies past its limit
 *  (">2"). Classes of whole numbers are named in their middle instead: their limits
 *  fall between two values. */
export function legendLimits(
	scale: ChoroplethScale,
	format: (value: number) => string
): LegendLimit[] {
	const rows = legendClasses(scale, null);
	format = telling(
		rows.flatMap(({ low, high }) => [low, high]),
		format,
		scale.method === 'quantile'
	);
	const count = rows.length;
	const [first, last] = [rows[0], rows[count - 1]];
	if (scale.whole || (count === 1 && first.low === first.high))
		return thinned(
			rows.map(({ low, high }, index) => ({
				at: index + 0.5,
				text: low === high ? format(low) : `${format(low)}–${format(high)}`
			})),
			count
		);
	const joints = rows.slice(1).map(({ low }, index) => ({ at: index + 1, text: format(low) }));
	return thinned(
		[
			{ at: 0, text: first.open === 'below' ? `<${format(first.high)}` : format(first.low) },
			// Both ends open: they name the joints beside them already.
			...(scale.open === 'both' ? joints.slice(1, -1) : joints),
			{ at: count, text: last.open === 'above' ? `>${format(last.low)}` : format(last.high) }
		],
		count
	);
}

/** The writer of the limits: the first that writes no two of `values` alike and none
 *  but zero as zero. `format`, rounded first to two decimals where `short`; failing
 *  that, as many significant digits as it takes. */
function telling(
	values: number[],
	format: (value: number) => string,
	short: boolean
): (value: number) => string {
	const different = [...new Set(values)];
	const tells = (write: (value: number) => string) => {
		const zeros = [write(0), write(-0)];
		return (
			new Set(different.map((value) => write(value))).size === different.length &&
			different.every((value) => value === 0 || !zeros.includes(write(value)))
		);
	};
	const writers = [
		...(short ? [(value: number) => format(Math.round(value * 100) / 100)] : []),
		format,
		...[4, 6, 10].map(
			(digits) => (value: number) => formatNumber(value, { maximumSignificantDigits: digits })
		)
	];
	return writers.find(tells) ?? format;
}

/** Both ends, and from left to right each limit that touches neither the last one kept
 *  nor the right end. */
function thinned(limits: LegendLimit[], count: number): LegendLimit[] {
	const start = ({ at, text }: LegendLimit) =>
		// Centred on its joint, or against the end it is at.
		(at / count) * BAR_EM - widthOf(text) * (at === 0 ? 0 : at === count ? 1 : 0.5);
	const touch = (one: LegendLimit, next: LegendLimit) =>
		start(one) + widthOf(one.text) + GAP_EM > start(next);
	const end = limits[limits.length - 1];
	const kept = [limits[0]];
	for (const limit of limits.slice(1, -1))
		if (!touch(kept[kept.length - 1], limit) && !touch(limit, end)) kept.push(limit);
	return limits.length > 1 ? [...kept, end] : kept;
}
