// Joining an indicator's values onto tiled geometry, via MapLibre feature-state.
//
// The results surface ships geometry ONCE as immutable vector tiles and attaches
// the selected metric's values per feature at runtime. Switching metric therefore
// touches no geometry: no refetch, no re-parse, and no re-tiling in the worker.
//
// The values arrive as columns (canonical id order + aligned Float64Array, NaN =
// no value; see #lib/api/valuesTransport). Applying them is ONE pass of
// setFeatureState. Only grids small enough for the GeoJSON transport (15k
// cells) are joined at all; ADR 0012 has the cost.
// Replacing a previous metric is a source-wide wipe first: MapLibre's
// removeFeatureState with no id clears the source layer in O(1), against an
// O(n) per-id removal diff (~200 ms) — at the price of also clearing `hover`,
// which the caller re-sets (one call).
//
// Deliberately NOT chunked across frames: MapLibre re-applies the accumulated
// state to every cached tile's buckets each dirty frame (`updatePaintArrays`),
// so N slices cost N re-evaluations of everything already applied — measured
// strictly worse (8 long tasks vs ≤1) than the single coalesce. The per-switch
// floor is the one bucket rebuild, bounded by the tile policy's per-tile budget.
import type { Map as MlMap } from 'maplibre-gl';

/** Only what this needs of the map, so it is testable against a recording fake. */
type FeatureStateTarget = Pick<MlMap, 'setFeatureState' | 'removeFeatureState'>;

/**
 * Paint `values[i]` onto feature `ids[i]` as feature-state `v`, skipping NaN
 * (no value ⇒ no state ⇒ the opacity expression hides the feature).
 *
 * `sourceLayer` is the tile layer name for a vector source, `undefined` for GeoJSON.
 */
export function applyFeatureValues(
	map: FeatureStateTarget,
	source: string,
	sourceLayer: string | undefined,
	ids: readonly string[],
	values: ArrayLike<number>
): void {
	const n = ids.length;
	for (let i = 0; i < n; i++) {
		const v = values[i];
		// NaN !== NaN: the one self-inequal value, cheaper than Number.isNaN here.
		if (v === v) map.setFeatureState({ source, sourceLayer, id: ids[i] }, { v });
	}
}

/**
 * Clear ALL feature-state on the source layer — the previous metric's values
 * and everything else, `hover` included; re-set hover after if one is active.
 */
export function clearFeatureValues(
	map: FeatureStateTarget,
	source: string,
	sourceLayer: string | undefined
): void {
	map.removeFeatureState({ source, sourceLayer });
}
