// The one map-feature hover controller. On pointer move it hit-tests the
// interactive layers, takes the topmost hit its layer resolves, exposes it
// reactively (for the tooltip and a <FeatureState> highlight), and is the only
// writer of the pointer cursor. It DETECTS only; the highlight itself is paint
// (`feature-state.hover`, see `layers/paint.ts`), and `MapHover` draws the rest.
import type { Map as MlMap, MapMouseEvent, PointLike } from 'maplibre-gl';

import type { TooltipDescriptor } from './tooltip';

/** One hover-interactive MapLibre layer: it highlights under the pointer, and
 *  shows a tooltip iff it has one. */
export interface HoverLayer {
	tooltip?: TooltipDescriptor;
	/** Below this zoom the layer's tiles carry aggregate blocks, not features. A
	 *  block carries its own aggregate of each attribute (the value it is painted
	 *  with), so a hit on one is real, and is marked `aggregate`. */
	nativeMinZoom?: number | null;
	/** What a hit reports, or null for a miss so the layer below gets its turn:
	 *  an unpainted result cell must not hide the input layer under it. Defaults
	 *  to the feature's own properties. */
	resolve?: (feature: QueriedFeature) => Record<string, unknown> | null;
}

interface HoveredFeature {
	layerId: string;
	/** The registration the hit came from: what it shows is decided with it. */
	layer: HoverLayer;
	source: string;
	sourceLayer?: string;
	id: string | number | undefined;
	properties: Record<string, unknown>;
	/** The hit is an overview block: its values aggregate the features under it. */
	aggregate: boolean;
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

interface FeatureHoverOptions {
	/** The hover-interactive layers by MapLibre layer id, read at each hit-test. */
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
		if (!layer) continue;
		const properties = layer.resolve ? layer.resolve(f) : (f.properties ?? {});
		if (properties === null) continue;
		return {
			layerId: f.layer.id,
			layer,
			source: f.source,
			sourceLayer: f.sourceLayer,
			id: f.id,
			properties,
			aggregate: layer.nativeMinZoom != null && zoom < layer.nativeMinZoom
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
	// Raw: a hit is replaced whole, never mutated, and must keep the identity of the
	// registration it came from (a deep proxy would not).
	let current = $state.raw<HoveredFeature | null>(null);

	$effect(() => {
		const map = getMap();
		if (!map) return;
		let raf = 0;
		// Where the pointer rests, for a hit-test with no move: none while it is off
		// the map or the camera is moving under it.
		let pointer: { point: PointLike; lngLat: [number, number] } | null = null;

		const clear = () => {
			pointer = null;
			current = null;
			map.getCanvas().style.cursor = '';
		};

		const hitTest = () => {
			if (!pointer) return;
			const layers = opts.layers();
			const ids = [...layers.keys()].filter((id) => map.getLayer(id));
			const hits = ids.length ? map.queryRenderedFeatures(pointer.point, { layers: ids }) : [];
			const picked = pickTopmost(hits, layers, map.getZoom());
			map.getCanvas().style.cursor = picked ? 'pointer' : '';
			const next = picked && { ...picked, lngLat: pointer.lngLat };
			// An unchanged hit is no change: the highlight it would rewrite renders a
			// frame, and that frame's `idle` would hit-test again, forever.
			if (!sameHover(current, next)) current = next;
		};

		const onMove = (e: MapMouseEvent) => {
			pointer = { point: e.point, lngLat: [e.lngLat.lng, e.lngLat.lat] };
			if (raf) return; // coalesce to one hit-test per frame
			raf = requestAnimationFrame(() => {
				raf = 0;
				hitTest();
			});
		};

		map.on('mousemove', onMove);
		map.on('mouseout', clear);
		// The camera moved under a still pointer: the feature beneath it changed, or a
		// zoom crossed into aggregate blocks. The next move hit-tests afresh.
		map.on('movestart', clear);
		// What is drawn under a still pointer changed: another metric painted on the
		// same tiles, a layer hidden, new tiles in. `idle` is when the frame settles,
		// so the hit-test reads what is on screen.
		map.on('idle', hitTest);
		return () => {
			if (raf) cancelAnimationFrame(raf);
			map.off('mousemove', onMove);
			map.off('mouseout', clear);
			map.off('movestart', clear);
			map.off('idle', hitTest);
			map.getCanvas().style.cursor = '';
		};
	});

	return {
		get current() {
			return current;
		}
	};
}

function sameHover(a: HoveredFeature | null, b: HoveredFeature | null): boolean {
	if (a === b) return true;
	if (!a || !b) return false;
	return (
		a.layerId === b.layerId &&
		a.layer === b.layer &&
		a.id === b.id &&
		a.aggregate === b.aggregate &&
		a.lngLat[0] === b.lngLat[0] &&
		a.lngLat[1] === b.lngLat[1] &&
		shallowEqual(a.properties, b.properties)
	);
}

function shallowEqual(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
	const keys = Object.keys(a);
	return keys.length === Object.keys(b).length && keys.every((key) => Object.is(a[key], b[key]));
}
