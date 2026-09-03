// The choropleth SCALE: classify a value array into interior breaks, then map them
// to ramp colours → the ONE `ChoroplethScale` that drives the map `step` expression,
// the legend swatches, and the histogram bars. Pure + framework-agnostic. This is the
// single canonical builder (it replaced the former server-meta vs client-values
// split), so every choropleth — Explore map, Results, legend — shares one code path
// and the map + legend can never drift.
import { classify, type Classification } from './classification';

/** A classed colour scale: `colors` low→high with `colors.length - 1` interior
 *  `breaks`. `min`/`max` bound the legend. */
export interface ChoroplethScale {
	breaks: number[];
	colors: string[];
	min: number;
	max: number;
}

/** Pick `n` evenly-spaced colours from a ramp (n ≤ ramp.length keeps the ends). */
export function sampleRamp(ramp: readonly string[], n: number): string[] {
	if (n <= 1) return [ramp[ramp.length - 1]];
	if (n >= ramp.length) return [...ramp];
	return Array.from({ length: n }, (_, i) => ramp[Math.round((i / (n - 1)) * (ramp.length - 1))]);
}

/** Build the choropleth scale CLIENT-side from a raw value array: classify into
 *  interior `breaks` (method + class count), then map to `breaks.length + 1` ramp
 *  colours. Empty/degenerate values → a single class (the ramp's high colour).
 *
 *  `domain` pins the scale's extent to a fixed `[min, max]` rather than the data's
 *  own, so the same unit rules identically across cities and re-runs — pass
 *  `fixedScaleFor(unit)?.domain` (see `fixedScales.ts`). With a domain even an empty
 *  value array yields the domain's full legend instead of a degenerate 0–0 scale. */
export function choroplethScale(
	values: ArrayLike<number>,
	classification: Classification,
	ramp: readonly string[],
	domain?: readonly [number, number]
): ChoroplethScale {
	let finiteCount = 0;
	let min = domain?.[0] ?? 0;
	let max = domain?.[1] ?? 0;
	for (let index = 0; index < values.length; index += 1) {
		const value = values[index];
		if (!Number.isFinite(value)) continue;
		if (finiteCount === 0 && !domain) min = max = value;
		else if (!domain) {
			if (value < min) min = value;
			if (value > max) max = value;
		}
		finiteCount += 1;
	}
	if (finiteCount === 0 && !domain) {
		return { breaks: [], colors: [ramp[ramp.length - 1]], min: 0, max: 0 };
	}
	const breaks = classify(values, classification, domain);
	return { breaks, colors: sampleRamp(ramp, breaks.length + 1), min, max };
}

/** The class index a value falls in — the JS twin of the MapLibre `step` expression
 *  (value < breaks[0] → 0; breaks[i-1] ≤ value < breaks[i] → i; ≥ last break → last).
 *  The ONE place those semantics are written, so colour lookup and class counting
 *  cannot disagree about where a value lands. */
export function classIndex(scale: ChoroplethScale, value: number): number {
	const { breaks, colors } = scale;
	let i = 0;
	while (i < breaks.length && value >= breaks[i]) i++;
	return Math.min(i, colors.length - 1);
}

/** The class colour a single value maps to under a scale. Lets a chart/legend colour
 *  by the SAME scale the map paints, so map + legend + chart never drift. */
export function colorForValue(scale: ChoroplethScale, value: number): string {
	return scale.colors[classIndex(scale, value)];
}

/** How many values land in each class, low→high (length `scale.colors.length`). */
export function classCounts(scale: ChoroplethScale, values: ArrayLike<number>): number[] {
	const counts = new Array<number>(scale.colors.length).fill(0);
	for (let index = 0; index < values.length; index += 1) {
		const v = values[index];
		if (Number.isFinite(v)) counts[classIndex(scale, v)]++;
	}
	return counts;
}

/** A class holding at least this share of the features makes the map a near-uniform
 *  wash — the point at which the legend owes the reader an explanation. */
const CROWDED_SHARE = 0.6;

/** One line describing how well the scale actually separates THIS data, or `null`
 *  when it separates fine and the legend needs no caveat.
 *
 *  A choropleth silently fails in two ways, and both looked like a bug in the map to
 *  every reader who hit them. Classes can COLLAPSE: quantile breaks over a metric that
 *  is 91% one value all land on that value, `dedupeBreaks` drops them, and the whole
 *  city paints in the ramp's top colour with a legend still labelled 0–100. Or classes
 *  can survive but sit EMPTY, with nearly every feature crowded into one of them — the
 *  same flat wash, arrived at differently. Neither is an error to swallow: a collapsed
 *  classification is a finding about the data. Say it under the legend instead of
 *  making the reader query the database to discover the map was honest all along. */
export function scaleNote(
	scale: ChoroplethScale,
	values: ArrayLike<number>,
	requestedClasses: number
): string | null {
	const counts = classCounts(scale, values);
	const total = counts.reduce((a, b) => a + b, 0);
	if (total === 0) return null;
	const used = counts.filter((c) => c > 0).length;
	const share = Math.max(...counts) / total;
	const crowd = `${Math.round(share * 100)}% of cells in one class`;
	if (used < requestedClasses) return `${used} of ${requestedClasses} classes in use — ${crowd}`;
	return share >= CROWDED_SHARE ? crowd : null;
}
