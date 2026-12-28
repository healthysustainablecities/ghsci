// The choropleth SCALE: classify a value array into interior breaks, then map them
// to ramp colours → the ONE `ChoroplethScale` that drives the map `step` expression,
// and the legend swatches. Pure + framework-agnostic. This is the
// single canonical builder (it replaced the former server-meta vs client-values
// split), so every choropleth — the results map and its legend — shares one code path
// and the map + legend can never drift.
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
	const raw = classify(values, classification, domain);
	const breaks = whole ? dedupeBreaks(raw.map(Math.ceil), min, max) : raw;
	// Undivided values are one value and its float noise: named once.
	if (!domain && breaks.length === 0) max = min;
	const colors = sampleRamp(ramp, breaks.length + 1);
	return { breaks, colors, min, max, whole };
}
