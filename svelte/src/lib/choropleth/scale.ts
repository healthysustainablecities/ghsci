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
 *  colours. Empty/degenerate values → a single class (the ramp's high colour). */
export function choroplethScale(
	values: number[],
	classification: Classification,
	ramp: readonly string[]
): ChoroplethScale {
	const finite = values.filter((v) => Number.isFinite(v));
	if (finite.length === 0) {
		return { breaks: [], colors: [ramp[ramp.length - 1]], min: 0, max: 0 };
	}
	let min = finite[0];
	let max = finite[0];
	for (const v of finite) {
		if (v < min) min = v;
		if (v > max) max = v;
	}
	const breaks = classify(finite, classification);
	return { breaks, colors: sampleRamp(ramp, breaks.length + 1), min, max };
}

/** The class colour a single value maps to under a scale — the JS twin of the
 *  MapLibre `step` expression (value < breaks[0] → colors[0]; breaks[i-1] ≤ value <
 *  breaks[i] → colors[i]; ≥ last break → last colour). Lets a chart/legend colour by
 *  the SAME scale the map paints, so map + legend + chart never drift. */
export function colorForValue(scale: ChoroplethScale, value: number): string {
	const { breaks, colors } = scale;
	let i = 0;
	while (i < breaks.length && value >= breaks[i]) i++;
	return colors[Math.min(i, colors.length - 1)];
}
