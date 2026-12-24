// How the reader styled the map's layers (colour, size, opacity) — a runes singleton persisted to
// localStorage and shared across ALL projects. This is app/device UI state, NOT
// project config: it never touches the project draft/snapshot (a display
// preference must not change the reproducible analysis config).
//
// Class singleton with an SSR-guarded localStorage load on construct and a
// synchronous write-through (`persist()`) on every mutator — persistence never
// depends on effect scheduling. (A module-load `$effect.root` autosave, like
// ProjectStore's, did not reliably fire here in the running app; this store is
// pure synchronous localStorage with no backend/debounce, so it doesn't need
// one.) Key is `ghsci_map_prefs`. The preference SHAPE lives with the
// pure paint builders in `#lib/components/layers/paint.js` (the primary consumer);
// this store just wraps them in reactive state + persistence.
import type { LayerStyleOverride, MapPrefs } from '#lib/components/layers/paint.js';
import { readJson, writeJson } from './_localStore';

const PREFS_KEY = 'ghsci_map_prefs';

export class PreferencesStore {
	/** The live preferences. Components read these directly; the map's layers
	 *  derive their MapLibre paint from them, so edits apply to the map live. */
	prefs = $state<MapPrefs>({ layers: {} });

	constructor() {
		// SSR render + a missing/corrupt blob: keep defaults; persistence is
		// browser-only. `readJson` returns null on SSR/missing/parse-error, so we
		// only restore a blob that actually parsed.
		const stored = readJson<Partial<MapPrefs> | null>(PREFS_KEY, null);
		if (stored) this.prefs = { layers: { ...stored.layers } };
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
		this.prefs = { layers: {} };
		this.persist();
	}

	/** Write the current prefs to localStorage. Synchronous + called from every
	 *  mutator, so persistence never depends on effect scheduling. */
	private persist(): void {
		writeJson(PREFS_KEY, this.prefs);
	}
}

export const prefsStore = new PreferencesStore();
