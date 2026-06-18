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

export class MapCamera {
	/** The map has framed the target at least once and settled → lift the curtain. */
	revealed = $state(false);
	#fittedKey: string | null = null;
	#armed = false;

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
			map.once('idle', () => {
				this.revealed = true;
			});
		} else if (!loading) {
			this.revealed = true;
		}
	}
}
