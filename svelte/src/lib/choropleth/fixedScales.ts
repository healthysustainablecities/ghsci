// FIXED scales: the units whose choropleth breaks are a constant of the unit, not a
// function of the values on screen.
//
// Everywhere else in the kit, breaks come from the data (`classify`) — the right
// default for exploring one map, because it spends every class on the range that map
// actually covers. It is the wrong default for a COMPARATIVE instrument. GHSCI's
// whole claim is that Turin's number means the same thing as Bangkok's; with
// data-derived breaks the two maps use different rulers, so the same colour is a
// different number and reading one map against the other is meaningless. Worse, the
// breaks move when a city is recomputed, so a map does not even compare to itself.
//
// So: a unit with a defined, absolute range gets ONE ruler. `percent_0_100` is a share
// of population with access — 0 and 100 are real endpoints, not sample extremes, and
// the interesting comparison is against the range, not against this city's spread.
//
// The classification is pinned too, not just the domain. A user-chosen method or class
// count would reintroduce the same problem one level up (my map vs. your map), and
// quantile over a fixed domain is incoherent anyway — it would place the breaks by
// rank and then label them against an extent they were not derived from. Five equal
// classes give the round 0/20/40/60/80/100 legend a reader can hold in their head.
//
// Consequence, stated plainly: a saturated metric still paints mostly one colour.
// Turin's mapped-transit access really is ~99% population-weighted, and 91% of its
// grid cells sit at exactly 100 — no classifier can show variation that is not there,
// and one that appears to is lying. What the fixed scale buys is that the 6% of cells
// at zero stay visible, and that Turin's map can be laid next to another city's.
import type { Classification } from './classification';
import type { ChoroplethScale } from './scale';

/** A constant ruler: the extent the classes span, how they divide it, and what the
 *  legend calls their ends where those are not the extent's. */
interface FixedScale {
	domain: readonly [number, number];
	classification: Classification;
	ends?: Pick<ChoroplethScale, 'open' | 'whole'>;
}

const FIFTHS: Classification = { method: 'equal', classes: 5 };

/** Keyed by the `unit` token carried on every indicator result row (the machine token,
 *  e.g. `percent_0_100` — not the reader-facing `unit_label`, "% with access"). Units
 *  absent here classify from their data, as before. */
const FIXED_SCALES: Record<string, FixedScale> = {
	percent_0_100: { domain: [0, 100], classification: FIFTHS },
	// Per-cell access scores (binary 0/100 or the soft-threshold sigmoid) share
	// the percent ruler deliberately: same domain, same 5 classes, so maps stay
	// comparable across projects and scoring modes.
	score_0_100: { domain: [0, 100], classification: FIFTHS },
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
		const ends = range.every(Number.isInteger) ? { open: true } : { whole: true };
		return { domain: range, classification: FIFTHS, ends };
	}
	if (!unit) return null;
	return FIXED_SCALES[unit] ?? null;
}
