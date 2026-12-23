// App-level map visualization preferences — a runes singleton persisted to
// localStorage and shared across ALL projects. This is app/device UI state, NOT
// project config: it never touches the project draft/snapshot (a display
// preference must not change the reproducible analysis config).
//
// Class singleton with an SSR-guarded localStorage load on construct and a
// synchronous write-through (`persist()`) on every mutator — persistence never
// depends on effect scheduling. (A module-load `$effect.root` autosave, like
// ProjectStore's, did not reliably fire here in the running app; this store is
// pure synchronous localStorage with no backend/debounce, so it doesn't need
// one.) Key is `ghsci_map_prefs`. The preference SHAPE + defaults live with the
// pure paint builders in `#lib/components/layers/paint.js` (the primary consumer);
// this store just wraps them in reactive state + persistence.
import {
	DEFAULT_PREFS,
	type LayerStyleOverride,
	type MapPrefs
} from '#lib/components/layers/paint.js';
import { readJson, writeJson } from './_localStore';

const PREFS_KEY = 'ghsci_map_prefs';

/** A stored blob with today's defaults for what it lacks. The colours were `palette`
 *  once, which could not tell a choice of Viridis from the default: it is not read. */
const restore = (stored: Partial<MapPrefs>): MapPrefs => ({
	zoomScaling: stored.zoomScaling ?? DEFAULT_PREFS.zoomScaling,
	mapColours: stored.mapColours ?? DEFAULT_PREFS.mapColours,
	classification: stored.classification ?? DEFAULT_PREFS.classification,
	layers: { ...stored.layers }
});

export class PreferencesStore {
	/** The live preferences. Components read these directly; the map's layers
	 *  derive their MapLibre paint from them, so edits apply to the map live. */
	prefs = $state<MapPrefs>({ ...DEFAULT_PREFS, layers: {} });

	constructor() {
		// SSR render + a missing/corrupt blob: keep defaults; persistence is
		// browser-only. `readJson` returns null on SSR/missing/parse-error, so we
		// only restore a blob that actually parsed.
		const stored = readJson<Partial<MapPrefs> | null>(PREFS_KEY, null);
		if (stored) this.prefs = restore(stored);
	}

	/** Toggle zoom-scaling (geometry grows with zoom vs. a fixed pixel size). */
	setZoomScaling(on: boolean): void {
		this.prefs.zoomScaling = on;
		this.persist();
	}

	/** Set the maps' colours: `topic`, or a palette id (see `palettes.ts`). */
	setMapColours(id: string): void {
		this.prefs.mapColours = id;
		this.persist();
	}

	/** Patch the global choropleth classification (method and/or class count).
	 *  Applies to every choropleth unless a per-layer override
	 *  narrows it; classification is computed client-side, so this repaints live. */
	setClassification(patch: Partial<MapPrefs['classification']>): void {
		this.prefs.classification = { ...this.prefs.classification, ...patch };
		this.persist();
	}

	/** Merge a per-layer style patch (color / size / opacity) for `layerId`. */
	setLayerStyle(layerId: string, patch: Partial<LayerStyleOverride>): void {
		this.prefs.layers[layerId] = { ...this.prefs.layers[layerId], ...patch };
		this.persist();
	}

	/** Revert a single layer to its catalog defaults. */
	resetLayer(layerId: string): void {
		delete this.prefs.layers[layerId];
		this.persist();
	}

	/** Restore every preference to its default. */
	reset(): void {
		this.prefs = { ...DEFAULT_PREFS, layers: {} };
		this.persist();
	}

	/** Write the current prefs to localStorage. Synchronous + called from every
	 *  mutator, so persistence never depends on effect scheduling. */
	private persist(): void {
		writeJson(PREFS_KEY, this.prefs);
	}
}

export const prefsStore = new PreferencesStore();
