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
import { untrack } from 'svelte';

import type { TooltipDescriptor } from './tooltip';

/** One hover-interactive MapLibre layer: it highlights under the pointer, and
 *  shows a tooltip iff it has one. */
export interface HoverLayer {
	tooltip?: TooltipDescriptor;
	/** For a layer MapLibre cannot hit-test (a value raster): what is at a place,
	 *  null for nothing, undefined while the answer is not ready, and then `wake` is
	 *  called when it is, or `Unavailable` when it could not be loaded. It takes its
	 *  turn in draw order with the hit-tested layers. It registers from the moment it is
	 *  to be shown: until it is on the map, its answer is not ready. */
	at?: (lngLat: [number, number], wake: () => void) => PlacedHit | Unavailable | null | undefined;
	/** What a placed layer shows, whichever its file: an input layer's `type_slug`, or
	 *  `result`. It tells the raster that takes its place from another layer's. */
	slot?: string;
	/** The layer a placed one goes under: its turn while it is not on the map yet. */
	beforeId?: string;
	/** What a hit reports, or null for a miss so the layer below gets its turn:
	 *  an unpainted result cell must not hide the input layer under it. Defaults
	 *  to the feature's own properties. */
	resolve?: (feature: QueriedFeature) => Record<string, unknown> | null;
}

/** There may be a value, and it could not be loaded: a read after `retryAt` (epoch
 *  ms) asks for it again. */
export interface Unavailable {
	retryAt: number;
}

/** How many times in a row the controller asks again on its own. */
const RETRIES = 3;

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
	/** Whether the pinned card is of a layer no longer shown (another run's raster,
	 *  another metric): its value is an old one, kept until the new one is read. */
	readonly updating: boolean;
	/** Why the last read gave no card, and where it was made: Enter found `nothing` at
	 *  the centre of the map, or the value there (or of the pinned card) was
	 *  `unavailable`, which a tap is told too, until it can be read. */
	readonly missed: { why: 'nothing' | 'unavailable'; lngLat: [number, number] } | null;
	/** What lies under a card being updated, or under the message that a value was
	 *  `unavailable`: its hover card would cover that one. */
	readonly over: HoveredFeature | null;
	/** How many times the map has answered Enter, or said a value was unavailable:
	 *  the same answer again is news. */
	readonly reads: number;
	/** Close the pinned card, or the message shown in its place. */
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
	let missed = $state.raw<FeatureHover['missed']>(null);
	let over = $state.raw<HoveredFeature | null>(null);
	let reads = $state(0);
	const updating = $derived(!!pinned && !opts.layers().has(pinned.layerId));
	// The registrations changed, and the placed ones have not been read since.
	let changed = false;
	$effect(() => {
		const registered = [...opts.layers().values()];
		changed = true;
		untrack(() => {
			// A raster hidden, or that could not be had, and none in its place: nothing
			// is coming for its card.
			const gone = pinned?.layer.at && updating ? pinned.layer : null;
			if (gone && !registered.some((layer) => layer.at && layer.slot === gone.slot)) pinned = null;
			getMap()?.triggerRepaint();
		});
	});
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
		let attached = true;
		pointer = null;

		const placedIds = () => [...opts.layers()].filter(([, layer]) => layer.at).map(([id]) => id);

		// The topmost hit, and whether a placed layer above it had no answer yet, or one
		// that could not be loaded: the hover shows what is known meanwhile, a read
		// waits for the answer or says there is none to be had. With a `slot`, nothing is
		// looked for under that slot's raster once it has no value there, nor waited for
		// above it.
		interface Hit {
			picked: Omit<HoveredFeature, 'lngLat'> | null;
			pending: boolean;
			retryAt?: number;
		}
		const hitAt = (point: PointLike, slot?: string): Hit => {
			const layers = opts.layers();
			const ids = [...layers.keys()].filter((id) => map.getLayer(id));
			const tested = ids.filter((id) => !layers.get(id)!.at);
			const hits = tested.length ? map.queryRenderedFeatures(point, { layers: tested }) : [];
			const picked = pickTopmost(hits, layers);
			// A placed layer registers only while it shows, or is about to.
			const placed = placedIds();
			let pending = false;
			let retryAt: number | undefined;
			// Draw order decides between the two kinds: topmost first.
			const order = map.getLayersOrder();
			const floor = picked ? order.indexOf(picked.layerId) : -1;
			const turn = (id: string) => {
				if (map.getLayer(id)) return order.indexOf(id);
				const above = order.indexOf(layers.get(id)!.beforeId ?? '');
				return above < 0 ? Infinity : above - 0.5;
			};
			const { lng, lat } = placed.length ? map.unproject(point) : { lng: 0, lat: 0 };
			for (const id of placed.sort((a, b) => turn(b) - turn(a))) {
				if (turn(id) < floor) break;
				const layer = layers.get(id)!;
				const hit = map.getLayer(id) ? layer.at!([lng, lat], retestPlaced) : undefined;
				if (hit === undefined) pending = true;
				else if (hit && 'retryAt' in hit) retryAt = Math.min(hit.retryAt, retryAt ?? Infinity);
				else if (hit)
					return { picked: { layerId: id, layer, source: '', ...hit }, pending, retryAt };
				else if (slot && layer.slot === slot) return { picked: null, pending: false };
			}
			return { picked, pending, retryAt };
		};

		// Asks again for a value that could not be loaded, with nothing moving, at its
		// `retryAt`. One for the pointer and one for the pin. An answer, or nothing left
		// to ask for, ends it.
		const createRetry = () => {
			let timer: ReturnType<typeof setTimeout> | undefined;
			let tries = 0;
			const reset = () => {
				clearTimeout(timer);
				tries = 0;
			};
			return {
				reset,
				/** Follow up on a hit-test; whether it is still worth waiting for. */
				follow({ pending, retryAt }: Hit): boolean {
					clearTimeout(timer);
					if (retryAt === undefined) {
						if (!pending) tries = 0;
						return true;
					}
					if (tries === RETRIES) return false;
					timer = setTimeout(() => {
						tries += 1;
						retestPlaced();
					}, retryAt - Date.now());
					return true;
				}
			};
		};
		const hoverRetry = createRetry();
		const pinRetry = createRetry();

		const hitTest = () => {
			if (!pointer) return hoverRetry.reset();
			const hit = hitAt(pointer.point);
			hoverRetry.follow(hit);
			const { picked } = hit;
			// The pointer cursor promises a click does something: a card to pin.
			setCursor(picked?.layer.tooltip ? 'pointer' : '');
			const next = picked && { ...picked, lngLat: pointer.lngLat };
			// An unchanged hit is no change: the highlight it would rewrite renders a
			// frame, and that frame's `idle` would hit-test again, forever.
			if (!sameHover(current, next)) current = next;
		};

		// The pinned feature, looked up again where it was pinned. A raster's card stays
		// that raster's (`slot`): no value there now, or another layer drawn over it, is a
		// miss, never the other layer's card. Off-screen it is left as it was (nothing is
		// drawn there to read); a miss closes the card. One whose value cannot be loaded
		// waits for it; when it never comes the card stays only if its own layer is still
		// the one shown, not as another run's value passed off as this one's.
		// Before `idle` only a placed answer counts, and not for a hit-tested pin still
		// shown: its layer may be half drawn, and a miss would close it. Then the frame
		// asked for decides, at its `idle`.
		const pinTest = (idle: boolean) => {
			if (!pinned) return pinRetry.reset();
			const { x, y } = map.project(pinned.lngLat);
			const canvas = map.getCanvas();
			if (x < 0 || y < 0 || x > canvas.clientWidth || y > canvas.clientHeight)
				return pinRetry.reset();
			const { at, slot } = pinned.layer;
			const hit = hitAt([x, y], slot);
			const { picked, pending, retryAt } = hit;
			const placed = pending || retryAt !== undefined || picked?.layer.at;
			over = picked && { ...picked, lngLat: pinned.lngLat };
			if (!idle && !at && !(updating && placed)) return map.triggerRepaint();
			// A hit-tested card whose layer is still on stays that layer's too, and waits for
			// no raster. The source names the layer: a polygon's fill and outline are two ids.
			if (!at && !updating && picked?.source !== pinned.source) {
				pinRetry.reset();
				pinned = null;
				return;
			}
			const waiting = pinRetry.follow(hit);
			if (pending) return;
			if (retryAt !== undefined) {
				if (waiting || !updating) return;
				missed = { why: 'unavailable', lngLat: pinned.lngLat };
				pinned = null;
				reads += 1;
				return;
			}
			const same = !at || picked?.layer.slot === slot;
			const next = same && picked?.layer.tooltip ? { ...picked, lngLat: pinned.lngLat } : null;
			if (!sameHover(pinned, next)) pinned = next;
		};

		// The message that a value could not be loaded goes once its place has an answer.
		const missTest = () => {
			if (missed?.why !== 'unavailable') return;
			const { x, y } = map.project(missed.lngLat);
			const { pending, retryAt } = hitAt([x, y]);
			if (!pending && retryAt === undefined) missed = null;
		};

		const onMove = (e: MapMouseEvent) => {
			pointer = { point: e.point, lngLat: [e.lngLat.lng, e.lngLat.lat] };
			hoverRetry.reset();
			if (raf) return; // coalesce to one hit-test per frame
			raf = requestAnimationFrame(() => {
				raf = 0;
				hitTest();
			});
		};

		// A click or Enter whose answer is not ready is made again once it is
		// (`retestPlaced`), and only then pins and is said: never "nothing" first. It is
		// made at the place it was asked about, wherever inertia has carried that since.
		let deferred: { lngLat: [number, number]; enter: boolean } | null = null;
		const read = (point: PointLike, lngLat: [number, number], enter: boolean) => {
			const { picked, pending, retryAt } = hitAt(point);
			deferred = pending ? { lngLat, enter } : null;
			missed = null;
			if (pending) return;
			const unavailable = retryAt !== undefined;
			pinned = !unavailable && picked?.layer.tooltip ? { ...picked, lngLat } : null;
			pinRetry.reset();
			over = picked && { ...picked, lngLat };
			if (unavailable) missed = { why: 'unavailable', lngLat };
			else if (enter && !pinned) missed = { why: 'nothing', lngLat };
			if (enter || unavailable) reads += 1;
		};

		const onClick = (e: MapMouseEvent) => read(e.point, [e.lngLat.lng, e.lngLat.lat], false);

		// The canvas is what holds the map's keyboard focus (MapLibre's keyboard
		// handler pans and zooms it). A key a control already handled is theirs.
		const onKey = (e: KeyboardEvent) => {
			if (e.key !== 'Enter' || e.defaultPrevented) return;
			e.preventDefault();
			const canvas = map.getCanvas();
			const centre = map.getCenter();
			read([canvas.clientWidth / 2, canvas.clientHeight / 2], [centre.lng, centre.lat], true);
		};

		const retest = () => {
			hitTest();
			if (deferred) read(map.project(deferred.lngLat), deferred.lngLat, deferred.enter);
			missTest();
		};
		// What is drawn changed: another metric painted, a layer hidden, new tiles in.
		// `idle` is when the frame settles, so the hit-tests read what is on screen.
		const onIdle = () => {
			retest();
			pinTest(true);
		};
		// A placed layer may have another answer: one that was not ready, one to ask for
		// again, or a new registration's. It is not read off the screen, so it does not
		// wait for `idle`, which never comes while any tile in view hangs.
		const retestPlaced = () => {
			if (!attached) return;
			retest();
			pinTest(false);
		};
		// Once per change, and again as each new raster comes onto the map.
		let coming = 0;
		const onRender = () => {
			const missing = placedIds().filter((id) => !map.getLayer(id)).length;
			if (!changed && missing === coming) return;
			changed = false;
			coming = missing;
			retestPlaced();
		};
		// The camera moved: a read waiting for its answer would land somewhere else.
		const onMoveStart = () => {
			deferred = null;
			clear();
		};

		map.on('mousemove', onMove);
		map.on('click', onClick);
		const canvas = map.getCanvas();
		canvas.addEventListener('keydown', onKey);
		map.on('mouseout', clear);
		// The camera moved under a still pointer: the feature beneath it changed. The
		// next move hit-tests afresh. The pin
		// stays: its card is anchored to the map, and moves with it.
		map.on('movestart', onMoveStart);
		map.on('idle', onIdle);
		map.on('render', onRender);
		return () => {
			attached = false;
			if (raf) cancelAnimationFrame(raf);
			hoverRetry.reset();
			pinRetry.reset();
			map.off('mousemove', onMove);
			map.off('click', onClick);
			canvas.removeEventListener('keydown', onKey);
			map.off('mouseout', clear);
			map.off('movestart', onMoveStart);
			map.off('idle', onIdle);
			map.off('render', onRender);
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
		get updating() {
			return updating;
		},
		get missed() {
			return missed;
		},
		get over() {
			return updating || missed?.why === 'unavailable' ? over : null;
		},
		get reads() {
			return reads;
		},
		unpin() {
			pinned = null;
			missed = null;
		},
		dismiss() {
			pinned = null;
			missed = null;
			clear();
		}
	};
}

/** Whether two hits name the same feature of the same layer, saying the same: a
 *  cell keeps its id across runs, so its value is what tells a new answer. */
export function sameFeature(a: HoveredFeature | null, b: HoveredFeature | null): boolean {
	return (
		!!a &&
		!!b &&
		a.layerId === b.layerId &&
		a.id != null &&
		a.id === b.id &&
		shallowEqual(a.properties, b.properties)
	);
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
