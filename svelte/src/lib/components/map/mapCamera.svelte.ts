// The map-camera controller: a single state machine for one-shot keyed framing
// + an anti-flicker reveal, shared by every map shell (the declarative BaseMap,
// the imperative MapPreview). Built on the pure helpers in `mapCamera.ts`.
//
// Why a controller (not a per-component effect): all three map stacks need the
// SAME behaviour — fit the camera exactly once per distinct target (so a user's
// pan/zoom within a project is preserved, but a project/region switch re-frames),
// then lift an opaque curtain only once the camera has SETTLED at the target
// (MapLibre `idle` = camera done + basemap tiles loaded), so the world→target
// jump and the tile pop-in are never seen. Keeping that in one tested unit stops
// the three copies from drifting (the bug this consolidates away).
import type { FitBoundsOptions, Map as MlMap } from 'maplibre-gl';
import { bboxKey, fitMapToBbox, type MapBbox } from './mapCamera';

export interface MapCameraSyncOptions {
	/** The framing target is still being fetched. While true, a bounds-less map
	 *  waits (curtain stays up); once false with no valid bounds (e.g. an error),
	 *  the curtain reveals anyway so it can never hang. */
	loading?: boolean;
	/** fitBounds options; defaults to the shared DEFAULT_FIT_OPTIONS (instant). */
	fit?: FitBoundsOptions;
}

/** How long the curtain may stay up after the camera has framed the target.
 *  MapLibre fires `idle` only once EVERY source has settled, so a single tile
 *  request that hangs (one slow basemap tile from the CDN is enough) means it
 *  never fires at all — and the curtain then sits over a map that is fully
 *  painted underneath, until something unrelated repaints it. A window resize
 *  was the only cure. The fit is instant, so by the time this timer starts the
 *  camera is ALREADY at the target: it bounds nothing but how long we keep
 *  hiding tile pop-in, which is worth a few seconds and never worth a hang. */
const REVEAL_TIMEOUT_MS = 4000;

export class MapCamera {
	/** The map has framed the target at least once and settled → lift the curtain. */
	revealed = $state(false);
	#fittedKey: string | null = null;
	#armed = false;
	#disarm = () => {};

	/** Drive from a consumer `$effect` with the live map, target bounds, and a
	 *  stable key (e.g. the project id). Fits once per distinct key; arms the
	 *  reveal on the first settle. Idempotent — safe to call on every effect run. */
	sync(
		map: MlMap | undefined,
		bounds: MapBbox | null | undefined,
		key: string | null,
		{ loading = false, fit }: MapCameraSyncOptions = {}
	): void {
		if (!map) return;

		const k = bboxKey(bounds, key ?? '');
		if (k && this.#fittedKey !== k && fitMapToBbox(map, bounds, fit)) {
			this.#fittedKey = k;
		}

		// Arm the reveal exactly once: wait for the first fit to settle so the
		// curtain never lifts on the world view or mid-tile-load. If loading
		// finished without a target (error / no region), reveal so it can't hang.
		if (this.#armed || this.revealed) return;
		if (this.#fittedKey) {
			this.#armed = true;
			const reveal = () => {
				this.revealed = true;
			};
			// A settled map fires no FURTHER `idle`, so waiting for one here waits
			// forever — and `idle` may never come at all (see REVEAL_TIMEOUT_MS).
			// Neither case may outlive the curtain.
			if (map.loaded()) reveal();
			else {
				map.once('idle', reveal);
				const timer = setTimeout(reveal, REVEAL_TIMEOUT_MS);
				this.#disarm = () => {
					map.off('idle', reveal);
					clearTimeout(timer);
				};
			}
		} else if (!loading) {
			this.revealed = true;
		}
	}

	/** Drop the pending reveal: the map is going away, and neither its `idle`
	 *  listener nor the timeout may outlive it. */
	dispose(): void {
		this.#disarm();
	}
}
