// Generic map-feature hover detection. On pointer move it finds the topmost
// feature among a set of interactive layers, exposes it reactively (for a tooltip
// + a <FeatureState> highlight), and drives the pointer cursor. Map-agnostic — the
// caller supplies which layer ids are interactive and how to map a source id back
// to a layer slug. This DETECTS only; the highlight itself is paint
// (`feature-state.hover`, see `explore/paint.ts`) applied via a `<FeatureState>`.
import type { Map as MlMap, MapMouseEvent } from 'maplibre-gl';

export interface HoveredFeature {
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
	source: string;
	sourceLayer?: string;
	id?: string | number;
	properties?: Record<string, unknown> | null;
}

export interface FeatureHoverOptions {
	/** The MapLibre layer ids to hit-test, recomputed reactively (e.g. the visible
	 *  layers' paint-layer ids). */
	interactiveLayerIds: () => string[];
	/** Map a queried feature's `source` id to a layer slug, or `null` to ignore it. */
	sourceToSlug: (source: string) => string | null;
}

export interface FeatureHover {
	readonly current: HoveredFeature | null;
}

/** Pure: choose the topmost non-cluster feature and resolve its slug. Exposed for
 *  unit tests (the runtime controller wraps this in pointer + rAF + cursor). */
export function pickTopmost(
	features: QueriedFeature[],
	sourceToSlug: (source: string) => string | null
): Omit<HoveredFeature, 'lngLat'> | null {
	for (const f of features) {
		if (f.properties?.cluster) continue; // skip cluster aggregates
		const slug = sourceToSlug(f.source);
		if (slug) {
			return {
				slug,
				source: f.source,
				sourceLayer: f.sourceLayer,
				id: f.id,
				properties: f.properties ?? {}
			};
		}
	}
	return null;
}

/** Create a hover controller. MUST be called during component init (it registers a
 *  `$effect`); pass `() => map` so it attaches once the map exists and detaches on
 *  teardown. Returns a reactive `{ current }`. */
export function createFeatureHover(
	getMap: () => MlMap | undefined,
	opts: FeatureHoverOptions
): FeatureHover {
	let current = $state<HoveredFeature | null>(null);

	$effect(() => {
		const map = getMap();
		if (!map) return;
		let raf = 0;

		const clear = () => {
			current = null;
			map.getCanvas().style.cursor = '';
		};

		const onMove = (e: MapMouseEvent) => {
			if (raf) return; // coalesce to one hit-test per frame
			raf = requestAnimationFrame(() => {
				raf = 0;
				const ids = opts.interactiveLayerIds().filter((id) => map.getLayer(id));
				const hits = ids.length ? map.queryRenderedFeatures(e.point, { layers: ids }) : [];
				const picked = pickTopmost(hits, opts.sourceToSlug);
				if (!picked) {
					clear();
					return;
				}
				map.getCanvas().style.cursor = 'pointer';
				current = { ...picked, lngLat: [e.lngLat.lng, e.lngLat.lat] };
			});
		};

		map.on('mousemove', onMove);
		map.on('mouseout', clear);

		return () => {
			if (raf) cancelAnimationFrame(raf);
			map.off('mousemove', onMove);
			map.off('mouseout', clear);
			map.getCanvas().style.cursor = '';
		};
	});

	return {
		get current() {
			return current;
		}
	};
}
