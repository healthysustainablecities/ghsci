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
// `scaleNote` (see `scale.ts`) is what tells the reader the distribution is lopsided.
import type { Classification } from './classification';

/** A unit's constant ruler: the extent the classes span, and how they divide it. */
export interface FixedScale {
	domain: readonly [number, number];
	classification: Classification;
}

/** Keyed by the `unit` token carried on every indicator result row (the machine token,
 *  e.g. `percent_0_100` — not the reader-facing `unit_label`, "% with access"). Units
 *  absent here classify from their data, as before. */
const FIXED_SCALES: Record<string, FixedScale> = {
	percent_0_100: { domain: [0, 100], classification: { method: 'equal', classes: 5 } },
	// Per-cell access scores (binary 0/100 or the soft-threshold sigmoid) share
	// the percent ruler deliberately: same domain, same 5 classes, so maps stay
	// comparable across projects and scoring modes.
	score_0_100: { domain: [0, 100], classification: { method: 'equal', classes: 5 } }
};

/** The fixed scale for a unit token, or `null` to classify from the data. */
export function fixedScaleFor(unit: string | null | undefined): FixedScale | null {
	if (!unit) return null;
	return FIXED_SCALES[unit] ?? null;
}
