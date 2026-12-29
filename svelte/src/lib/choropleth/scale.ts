// The choropleth SCALE: classify a value array into interior breaks, then map them
// to ramp colours → the ONE `ChoroplethScale` that drives the map `step` expression,
// and the legend swatches. Pure + framework-agnostic, and the single builder, so a map
// and its legend can never drift.
import { bisectRight } from 'd3-array';
import { classify, dedupeBreaks, type Classification } from './classification';

/** A classed colour scale: `colors` low→high with `colors.length - 1`
 *  `breaks`. `min`/`max` bound the legend. `whole`: the values are whole numbers,
 *  so a class is named by the ones it holds. `open`: the values can pass `max`, or
 *  both `min` and `max`. */
export interface ChoroplethScale {
	breaks: number[];
	colors: string[];
	min: number;
	max: number;
	whole?: boolean;
	open?: 'above' | 'both';
	/** How the breaks were cut; none for set limits, such as walking distances. */
	method?: Classification['method'];
	/** Quantile classes that do not hold equal counts, as ties leave them. */
	uneven?: boolean;
	/** A map of squares that are yes or no: two classes, read by name and not by
	 *  their limits, so no bar. Null or absent words read "Yes" and "No". */
	answers?: { yes?: string | null; no?: string | null };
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
 *  value array yields the domain's full legend instead of a degenerate 0–0 scale.
 *
 *  `whole`: the values are counts, so a break between two whole numbers would only
 *  name a class with nothing in it. Each rounds up to the first value it holds. */
export function choroplethScale(
	values: ArrayLike<number>,
	classification: Classification,
	ramp: readonly string[],
	domain?: readonly [number, number],
	whole = false
): ChoroplethScale {
	let [min, max] = domain ?? [Infinity, -Infinity];
	if (!domain) {
		for (let index = 0; index < values.length; index += 1) {
			const value = values[index];
			if (!Number.isFinite(value)) continue;
			if (value < min) min = value;
			if (value > max) max = value;
		}
		// No value at all.
		if (min > max) return { breaks: [], colors: [ramp[ramp.length - 1]], min: 0, max: 0 };
	}
	const raw = classify(values, classification, domain);
	const breaks = whole ? dedupeBreaks(raw.map(Math.ceil), min, max) : raw;
	// Undivided values are one value and its float noise: named once.
	if (!domain && breaks.length === 0) max = min;
	const colors = sampleRamp(ramp, breaks.length + 1);
	const { method } = classification;
	const uneven = method === 'quantile' && !evenlyFilled(values, breaks);
	return { breaks, colors, min, max, whole, method, ...(uneven && { uneven }) };
}

/** Whether the classes hold the same number of values, to within 1 % of them all (one
 *  value at least). Counted as the map's `step` paints: a value at a break is in the
 *  class above it. */
function evenlyFilled(values: ArrayLike<number>, breaks: readonly number[]): boolean {
	const counts = new Array<number>(breaks.length + 1).fill(0);
	for (const value of Array.from(values).filter(Number.isFinite))
		counts[bisectRight(breaks, value)] += 1;
	const total = counts.reduce((sum, n) => sum + n, 0);
	return Math.max(...counts) - Math.min(...counts) <= Math.max(1, total / 100);
}
