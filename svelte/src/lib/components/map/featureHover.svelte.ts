// The one map-feature hover controller. On pointer move it hit-tests the
// interactive layers, takes the topmost hit its layer resolves, exposes it
// reactively (for the tooltip and a <FeatureState> highlight), and is the only
// writer of the pointer cursor. It DETECTS only; the highlight itself is paint
// (`feature-state.hover`, see `layers/paint.ts`).
import type { Map as MlMap, MapMouseEvent } from 'maplibre-gl';
import { untrack } from 'svelte';

import { isAggregateAtZoom } from './aggregateZoom';

/** One hover-interactive MapLibre layer. */
export interface HoverLayer {
	/** What the layer shows: the tooltip and highlight are about this slug. */
	slug: string;
	/** Below this zoom the layer's tiles carry aggregate blocks that reuse ONE
	 *  member's real id, so a hit there is a miss (see `aggregateZoom.ts`). */
	nativeMinZoom?: number | null;
	/** What a hit reports, or null for a miss so the layer below gets its turn:
	 *  an unpainted result cell must not hide the input layer under it. Defaults
	 *  to the feature's own properties. */
	resolve?: (feature: QueriedFeature) => Record<string, unknown> | null;
}

export interface HoveredFeature {
	layerId: string;
	slug: string;
	source: string;
	sourceLayer?: string;
	id: string | number | undefined;
	properties: Record<string, unknown>;
	lngLat: [number, number];
}

/** A queried feature, narrowed to what `pickTopmost` needs (also what
 *  `maplibregl.MapGeoJSONFeature` provides). */
export interface QueriedFeature {
	layer: { id: string };
	source: string;
	sourceLayer?: string;
	id?: string | number;
	properties?: Record<string, unknown> | null;
	state?: Record<string, unknown>;
}

export interface FeatureHoverOptions {
	/** The hover-interactive layers by MapLibre layer id. A change to that SET (a
	 *  layer hidden or shown) drops the hover, which may name a layer no longer
	 *  drawn. */
	layers: () => ReadonlyMap<string, HoverLayer>;
}

export interface FeatureHover {
	readonly current: HoveredFeature | null;
}

/** Pure: the topmost hit its layer resolves. `features` comes from
 *  `queryRenderedFeatures`, topmost first, so draw order is the precedence. */
export function pickTopmost(
	features: QueriedFeature[],
	layers: ReadonlyMap<string, HoverLayer>,
	zoom: number
): Omit<HoveredFeature, 'lngLat'> | null {
	for (const f of features) {
		if (f.properties?.cluster) continue; // a cluster aggregate, not a feature
		const layer = layers.get(f.layer.id);
		if (!layer || isAggregateAtZoom(layer.nativeMinZoom, zoom)) continue;
		const properties = layer.resolve ? layer.resolve(f) : (f.properties ?? {});
		if (properties === null) continue;
		return {
			layerId: f.layer.id,
			slug: layer.slug,
			source: f.source,
			sourceLayer: f.sourceLayer,
			id: f.id,
			properties
		};
	}
	return null;
}

/** Create the hover controller. MUST be called during component init (it registers
 *  `$effect`s); pass `() => map` so it attaches once the map exists and detaches on
 *  teardown. Returns a reactive `{ current }`. */
export function createFeatureHover(
	getMap: () => MlMap | undefined,
	opts: FeatureHoverOptions
): FeatureHover {
	let current = $state<HoveredFeature | null>(null);
	// A string, so a recomputed map with the same layers is no change.
	const layerSet = $derived([...opts.layers().keys()].join('\n'));

	function clear(map: MlMap) {
		current = null;
		map.getCanvas().style.cursor = '';
	}

	$effect(() => {
		const map = getMap();
		if (!map) return;
		let raf = 0;
		const onClear = () => clear(map);

		const onMove = (e: MapMouseEvent) => {
			if (raf) return; // coalesce to one hit-test per frame
			raf = requestAnimationFrame(() => {
				raf = 0;
				const layers = opts.layers();
				const ids = [...layers.keys()].filter((id) => map.getLayer(id));
				const hits = ids.length ? map.queryRenderedFeatures(e.point, { layers: ids }) : [];
				const picked = pickTopmost(hits, layers, map.getZoom());
				if (!picked) {
					onClear();
					return;
				}
				map.getCanvas().style.cursor = 'pointer';
				current = { ...picked, lngLat: [e.lngLat.lng, e.lngLat.lat] };
			});
		};

		map.on('mousemove', onMove);
		map.on('mouseout', onClear);
		// The camera moved under a still pointer: the feature beneath it changed, or a
		// zoom crossed into aggregate blocks. The next move hit-tests afresh.
		map.on('movestart', onClear);
		return () => {
			if (raf) cancelAnimationFrame(raf);
			map.off('mousemove', onMove);
			map.off('mouseout', onClear);
			map.off('movestart', onClear);
			map.getCanvas().style.cursor = '';
		};
	});

	// A layer hidden or shown: hiding fires no mouseleave, so the hover would
	// otherwise outlive its own layer.
	$effect(() => {
		void layerSet;
		const map = untrack(getMap);
		if (map) clear(map);
	});

	return {
		get current() {
			return current;
		}
	};
}
