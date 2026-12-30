// FIXED scales: the units whose choropleth breaks are a constant of the unit, not a
// function of the values on screen.
//
// Elsewhere the breaks come from the data (`classify`), so a city's map uses every
// colour (docs/adr/0032). A unit with real ends does not need that: 0 and 100 are
// where a share stops, not the lowest and highest of a sample, and fifths of the
// squares fail where half of them hold one value. Shares have as many equal classes as
// other maps have (`CLASSES`); the rest are pinned at five, where a limit or the middle
// class has a meaning of its own.
// `ghsci.reports.figures` (`MAP_KINDS`) classes the same maps the same way in print.
//
// A saturated metric still paints mostly one colour: 91% of Turin's cells are at
// exactly 100 for mapped-transit access, and no classifier can show variation that is
// not there.
import { CLASSES } from '#lib/colours/index.js';
import { formatNumber } from '#lib/utils.js';
import { classify, DEFAULT_CLASSIFICATION, type Classification } from './classification';
import { choroplethScale, type ChoroplethScale } from './scale';

/** A constant ruler: the extent the classes span, how they divide it, and what the
 *  legend calls their ends where those are not the extent's. */
interface FixedScale {
	domain: readonly [number, number];
	classification: Classification;
	ends?: Pick<ChoroplethScale, 'open' | 'whole'>;
}

const SHARES: Classification = { method: 'equal', classes: CLASSES };
const FIFTHS: Classification = { method: 'equal', classes: 5 };

/** Where the classes of a share, 0 to 100 %, meet. */
export const PERCENT_BREAKS: readonly number[] = classify([], SHARES, [0, 100]);

/** A limit of a share, 0 to 100, with its sign: 20%. */
export const percentText = (value: number): string =>
	formatNumber(value, { style: 'unit', unit: 'percent' });

/** Keyed by the `unit` token carried on every indicator result row (the machine token,
 *  e.g. `percent_0_100` — not the reader-facing `unit_label`, "% with access"). Units
 *  absent here classify from their data, as before. */
const FIXED_SCALES: Record<string, FixedScale> = {
	percent: { domain: [0, 100], classification: SHARES },
	percent_0_100: { domain: [0, 100], classification: SHARES },
	// Per-cell access scores (0 or 100) share the percent ruler deliberately: same
	// domain, same classes, so maps stay comparable across projects.
	score_0_100: { domain: [0, 100], classification: SHARES },
	// The vegetation index of a satellite layer. Its breaks fall on 0.2, the line the
	// app itself draws for "green", and bare ground or water below 0 joins the lowest
	// class: what matters on this map is how green, not how far below none.
	ndvi: { domain: [0, 1], classification: FIFTHS }
};

/** Whether a unit counts things in a cell. Its values are whole numbers, and on a
 *  100 m grid nearly all 0: a restaurant is in 4 % of Turin's cells, a pub in 1 %. So
 *  its classes break on whole numbers, its empty cells stay unpainted, and an
 *  overview block shows its busiest cell (`block_rule` on the server). */
export const isCount = (unit: string | null | undefined): boolean => unit === 'count';

/** The floor below which a map leaves a cell unpainted, or `null` to paint them all:
 *  0 people/km² is empty ground, and a cell that counts nothing has nothing to show.
 *  The summary and the legend stop at the same floor, so a count's classes divide
 *  the cells that hold something. */
export const emptyBelowFor = (
	item: { slug: string; unit?: string | null } | null | undefined
): number | null => (item?.slug === 'population_per_sqkm' || isCount(item?.unit) ? 1 : null);

/** The fixed scale for a unit token, or `null` to classify from the data. `range` is the
 *  metric's own limits (`rangeOfMetric`), which win over its unit: a score around 0
 *  keeps 0 on the middle colour, and its values can pass them. Limits halfway between
 *  whole numbers are a class from 1 to 5: a class for each value, and named by it. */
export function fixedScaleFor(
	unit: string | null | undefined,
	range: readonly [number, number] | null = null
): FixedScale | null {
	if (range) {
		const ends = range.every(Number.isInteger) ? { open: 'both' as const } : { whole: true };
		return { domain: range, classification: FIFTHS, ends };
	}
	if (!unit) return null;
	return FIXED_SCALES[unit] ?? null;
}

/** The scale of squares that hold 100 (yes) or 0 (no): two classes, in the first
 *  and last colour of the map's ramp. A block of squares seen from afar, which holds
 *  the share of its residents in a yes square, is painted yes from half. */
export function yesNoScale(
	ramp: (classes: number) => readonly string[],
	answers: NonNullable<ChoroplethScale['answers']>
): ChoroplethScale {
	const colors = ramp(CLASSES);
	return { breaks: [50], colors: [colors[0], colors.at(-1)!], min: 0, max: 100, answers };
}

/** The scale of a map: by its `fixed` ruler, or else by its own `values`, divided as
 *  `fallback` says. `ramp` gives the colours of so many classes; `whole` as in
 *  `choroplethScale`. */
export function classedScale(
	values: ArrayLike<number>,
	fixed: FixedScale | null | undefined,
	ramp: (classes: number) => readonly string[],
	{ fallback = DEFAULT_CLASSIFICATION, whole = false } = {}
): ChoroplethScale {
	const classification = fixed?.classification ?? fallback;
	return {
		...choroplethScale(values, classification, ramp(classification.classes), fixed?.domain, whole),
		...fixed?.ends
	};
}
