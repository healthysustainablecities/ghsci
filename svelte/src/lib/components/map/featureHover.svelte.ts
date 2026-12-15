// The one map-feature interaction controller. On pointer move it hit-tests the
// interactive layers and takes the topmost hit its layer resolves (the hover); a
// click or tap on a layer with a tooltip pins that feature until it is dismissed
// (the pin: touch has no hover, and a pinned card can be read and left open).
// Enter on the focused map is the keyboard's click, at the centre of the view:
// the arrow keys move the map under it. It exposes all of this reactively for
// `MapHover`, writes the highlight of a hit-tested feature (`feature-state`
// `hover`, painted by `layers/paint.ts`; `MapHover` outlines a placed one), and is
// the only writer of the cursor.
import type { Map as MlMap, MapMouseEvent, PointLike } from 'maplibre-gl';

import type { TooltipDescriptor } from './tooltip';

/** One hover-interactive MapLibre layer: it highlights under the pointer, and
 *  shows a tooltip iff it has one. */
export interface HoverLayer {
	tooltip?: TooltipDescriptor;
	/** For a layer MapLibre cannot hit-test (a value raster): what is at a place,
	 *  or null. An answer not ready yet is null now, and `wake` is called when it
	 *  is. It takes its turn in draw order with the hit-tested layers. */
	at?: (lngLat: [number, number], wake: () => void) => PlacedHit | null;
	/** What a hit reports, or null for a miss so the layer below gets its turn:
	 *  an unpainted result cell must not hide the input layer under it. Defaults
	 *  to the feature's own properties. */
	resolve?: (feature: QueriedFeature) => Record<string, unknown> | null;
}

/** A hit answered by position: a cell, with its outline to highlight. */
export interface PlacedHit {
	id: number;
	properties: Record<string, unknown>;
	outline: [number, number][];
}

export interface HoveredFeature {
	layerId: string;
	/** The registration the hit came from: what it shows is decided with it. */
	layer: HoverLayer;
	source: string;
	sourceLayer?: string;
	id: string | number | undefined;
	properties: Record<string, unknown>;
	/** A placed hit's outline; a hit-tested feature is highlighted by feature-state. */
	outline?: [number, number][];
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
	/** The feature under the pointer. */
	readonly current: HoveredFeature | null;
	/** The feature last clicked, tapped or read with Enter, while its card is open. */
	readonly pinned: HoveredFeature | null;
	/** Enter found nothing to read at the centre of the map, and nothing since. */
	readonly missed: boolean;
	/** How many times Enter has read the map: the same card read again is news. */
	readonly reads: number;
	/** Close the pinned card. */
	unpin(): void;
	/** Escape: close the pinned card and the hover card, until the pointer moves. */
	dismiss(): void;
}

/** Pure: the topmost hit its layer resolves. `features` comes from
 *  `queryRenderedFeatures`, topmost first, so draw order is the precedence. */
export function pickTopmost(
	features: QueriedFeature[],
	layers: ReadonlyMap<string, HoverLayer>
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
			properties
		};
	}
	return null;
}

/** Create the controller. MUST be called during component init (it registers
 *  `$effect`s); pass `() => map` so it attaches once the map exists and detaches on
 *  teardown. */
export function createFeatureHover(
	getMap: () => MlMap | undefined,
	opts: FeatureHoverOptions
): FeatureHover {
	// Raw: a hit is replaced whole, never mutated, and must keep the identity of the
	// registration it came from (a deep proxy would not).
	let current = $state.raw<HoveredFeature | null>(null);
	let pinned = $state.raw<HoveredFeature | null>(null);
	let missed = $state(false);
	let reads = $state(0);
	// Where the pointer rests, for a hit-test with no move: none while it is off the
	// map, the camera is moving under it, or the cards were dismissed.
	let pointer: { point: PointLike; lngLat: [number, number] } | null = null;

	const setCursor = (cursor: string) => {
		const map = getMap();
		if (map) map.getCanvas().style.cursor = cursor;
	};
	const clear = () => {
		pointer = null;
		current = null;
		setCursor('');
	};

	$effect(() => {
		const map = getMap();
		if (!map) return;
		let raf = 0;
		pointer = null;

		// A placed answer that was not ready is now: hit-test again once it is drawn.
		const wake = () => map.triggerRepaint();

		const hitAt = (point: PointLike): Omit<HoveredFeature, 'lngLat'> | null => {
			const layers = opts.layers();
			const ids = [...layers.keys()].filter((id) => map.getLayer(id));
			const tested = ids.filter((id) => !layers.get(id)!.at);
			const hits = tested.length ? map.queryRenderedFeatures(point, { layers: tested }) : [];
			const picked = pickTopmost(hits, layers);
			const placed = ids.filter(
				(id) => layers.get(id)!.at && map.getLayoutProperty(id, 'visibility') !== 'none'
			);
			if (!placed.length) return picked;
			// Draw order decides between the two kinds: topmost first.
			const order = map.getLayersOrder();
			const floor = picked ? order.indexOf(picked.layerId) : -1;
			const { lng, lat } = map.unproject(point);
			for (const id of placed.sort((a, b) => order.indexOf(b) - order.indexOf(a))) {
				if (order.indexOf(id) < floor) break;
				const layer = layers.get(id)!;
				const hit = layer.at!([lng, lat], wake);
				if (hit) return { layerId: id, layer, source: '', ...hit };
			}
			return picked;
		};

		const hitTest = () => {
			if (!pointer) return;
			const picked = hitAt(pointer.point);
			// The pointer cursor promises a click does something: a card to pin.
			setCursor(picked?.layer.tooltip ? 'pointer' : '');
			const next = picked && { ...picked, lngLat: pointer.lngLat };
			// An unchanged hit is no change: the highlight it would rewrite renders a
			// frame, and that frame's `idle` would hit-test again, forever.
			if (!sameHover(current, next)) current = next;
		};

		// The pinned feature, looked up again where it was pinned: a click there now
		// would pick this. Off-screen it is left as it was (nothing is drawn there to
		// read); a miss closes the card.
		const pinTest = () => {
			if (!pinned) return;
			const { x, y } = map.project(pinned.lngLat);
			const canvas = map.getCanvas();
			if (x < 0 || y < 0 || x > canvas.clientWidth || y > canvas.clientHeight) return;
			const picked = hitAt([x, y]);
			const next = picked?.layer.tooltip ? { ...picked, lngLat: pinned.lngLat } : null;
			if (!sameHover(pinned, next)) pinned = next;
		};

		const onMove = (e: MapMouseEvent) => {
			pointer = { point: e.point, lngLat: [e.lngLat.lng, e.lngLat.lat] };
			if (raf) return; // coalesce to one hit-test per frame
			raf = requestAnimationFrame(() => {
				raf = 0;
				hitTest();
			});
		};

		const onClick = (e: MapMouseEvent) => {
			const picked = hitAt(e.point);
			pinned = picked?.layer.tooltip ? { ...picked, lngLat: [e.lngLat.lng, e.lngLat.lat] } : null;
			missed = false;
		};

		// The canvas is what holds the map's keyboard focus (MapLibre's keyboard
		// handler pans and zooms it). A key a control already handled is theirs.
		const onKey = (e: KeyboardEvent) => {
			if (e.key !== 'Enter' || e.defaultPrevented) return;
			e.preventDefault();
			const canvas = map.getCanvas();
			const picked = hitAt([canvas.clientWidth / 2, canvas.clientHeight / 2]);
			const centre = map.getCenter();
			pinned = picked?.layer.tooltip ? { ...picked, lngLat: [centre.lng, centre.lat] } : null;
			missed = !pinned;
			reads += 1;
		};

		// What is drawn changed: another metric painted, a layer hidden, new tiles in,
		// a placed answer ready (`wake`). `idle` is when the frame settles, so the
		// hit-tests read what is on screen.
		const onIdle = () => {
			hitTest();
			pinTest();
		};

		map.on('mousemove', onMove);
		map.on('click', onClick);
		const canvas = map.getCanvas();
		canvas.addEventListener('keydown', onKey);
		map.on('mouseout', clear);
		// The camera moved under a still pointer: the feature beneath it changed. The
		// next move hit-tests afresh. The pin
		// stays: its card is anchored to the map, and moves with it.
		map.on('movestart', clear);
		map.on('idle', onIdle);
		return () => {
			if (raf) cancelAnimationFrame(raf);
			map.off('mousemove', onMove);
			map.off('click', onClick);
			canvas.removeEventListener('keydown', onKey);
			map.off('mouseout', clear);
			map.off('movestart', clear);
			map.off('idle', onIdle);
			map.getCanvas().style.cursor = '';
		};
	});

	// The highlight, written here and not with svelte-maplibre-gl's <FeatureState>:
	// that one removes state from a source that hiding its layer already removed, and
	// MapLibre reports the miss as a map error. A source that is gone (or not yet
	// back after a basemap switch) has no state left to write.
	$effect(() => {
		const map = getMap();
		const lit = [current, pinned].filter((f): f is HoveredFeature => f?.id != null && !f.outline);
		if (!map || !lit.length) return;
		const write = (on: boolean) => {
			for (const f of lit) {
				if (!map.getSource(f.source)) continue;
				const target = { source: f.source, sourceLayer: f.sourceLayer, id: f.id };
				if (on) map.setFeatureState(target, { hover: true });
				else map.removeFeatureState(target, 'hover');
			}
		};
		write(true);
		return () => write(false);
	});

	return {
		get current() {
			return current;
		},
		get pinned() {
			return pinned;
		},
		get missed() {
			return missed;
		},
		get reads() {
			return reads;
		},
		unpin() {
			pinned = null;
		},
		dismiss() {
			pinned = null;
			missed = false;
			clear();
		}
	};
}

/** Whether two hits name the same feature of the same layer. */
export function sameFeature(a: HoveredFeature | null, b: HoveredFeature | null): boolean {
	return !!a && !!b && a.layerId === b.layerId && a.id != null && a.id === b.id;
}

function sameHover(a: HoveredFeature | null, b: HoveredFeature | null): boolean {
	if (a === b) return true;
	if (!a || !b) return false;
	return (
		a.layerId === b.layerId &&
		a.layer === b.layer &&
		a.id === b.id &&
		a.lngLat[0] === b.lngLat[0] &&
		a.lngLat[1] === b.lngLat[1] &&
		shallowEqual(a.properties, b.properties)
	);
}

function shallowEqual(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
	const keys = Object.keys(a);
	return keys.length === Object.keys(b).length && keys.every((key) => Object.is(a[key], b[key]));
}
