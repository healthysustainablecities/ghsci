// Joining an indicator's values onto tiled geometry, via MapLibre feature-state.
//
// The results surface ships geometry ONCE as immutable vector tiles and attaches
// the selected metric's values per feature at runtime. Switching metric therefore
// touches no geometry: no refetch, no re-parse, and no re-tiling in the worker —
// which is what `setData()` on a rebuilt FeatureCollection used to cost on every
// click.
//
// MapLibre has no batch feature-state API, and doesn't need one: each call is an
// object write into a source-scoped map that touches no tile, and the source
// coalesces the accumulated changes once per frame. Tiles that load later (a pan,
// a zoom) replay the whole accumulated state on arrival, so nothing has to be
// re-applied as the viewport moves.
import type { Map as MlMap } from 'maplibre-gl';

/** feature id → the metric's value for that feature. */
export type ValueMap = Record<string, number>;

/** Only what this needs of the map, so it is testable against a recording fake. */
type FeatureStateTarget = Pick<MlMap, 'setFeatureState' | 'removeFeatureState'>;

/**
 * Move the painted values from `prev` to `next`, touching only what differs.
 *
 * The removal pass is the part that matters: a feature carrying a value from the
 * PREVIOUS metric, and absent from the next one, would otherwise keep it and paint
 * the old metric's colour inside the new map. MapLibre offers no source-layer-wide
 * removal of a single key — `removeFeatureState` rejects a key without an id, and
 * omitting the id wipes the whole source layer including `hover` — so the diff is
 * explicit.
 *
 * `sourceLayer` is the tile layer name for a vector source, `undefined` for GeoJSON.
 */
export function syncFeatureValues(
	map: FeatureStateTarget,
	source: string,
	sourceLayer: string | undefined,
	prev: ValueMap,
	next: ValueMap
): void {
	for (const id in next) {
		if (prev[id] === next[id]) continue;
		map.setFeatureState({ source, sourceLayer, id }, { v: next[id] });
	}
	for (const id in prev) {
		if (next[id] === undefined) map.removeFeatureState({ source, sourceLayer, id }, 'v');
	}
}
