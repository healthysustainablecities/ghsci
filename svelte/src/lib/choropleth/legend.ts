// The legend's classes: one row per colour of a `ChoroplethScale`, the range it
// spans and, once counted (`format=classes`), its cells and its share of the
// people. Pure, like the scale: the legend component only lays the rows out.
import type { ChoroplethScale } from './scale';

/** Each class's cells and people, for the breaks they were counted at. */
export interface ClassTally {
	breaks: readonly number[];
	cells: readonly number[];
	population: readonly number[] | null;
}

export interface LegendClass {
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
	/** The class's share of the people (0–1); null with no people to share. */
	share: number | null;
}

/** The scale's classes, low to high, with `tally` when it counts these breaks. */
export function legendClasses(scale: ChoroplethScale, tally: ClassTally | null): LegendClass[] {
	const counted =
		tally &&
		tally.breaks.length === scale.breaks.length &&
		tally.breaks.every((stop, index) => stop === scale.breaks[index])
			? tally
			: null;
	const people = counted?.population?.reduce((sum, n) => sum + n, 0) ?? 0;
	const last = scale.colors.length - 1;
	const lowest = (value: number) => (scale.whole ? Math.ceil(value) : value);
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
		share: counted?.population && people > 0 ? counted.population[index] / people : null
	}));
}
