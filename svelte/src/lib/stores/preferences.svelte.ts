// How the reader styled the map's layers (colour, size, opacity) — a runes singleton persisted to
// localStorage and shared across ALL projects. This is app/device UI state, NOT
// project config: it never touches the project draft/snapshot (a display
// preference must not change the reproducible analysis config).
//
// Every mutator writes through synchronously (`persist()`): a module-load
// `$effect.root` autosave, like ProjectStore's, did not reliably fire here. The
// preference SHAPE lives with the pure paint builders in
// `#lib/components/layers/paint.js`.
import type { LayerStyleOverride, MapPrefs } from '#lib/components/layers/paint.js';
import { readJson, writeJson } from './_localStore';

const PREFS_KEY = 'ghsci_map_prefs';

export class PreferencesStore {
	/** The live preferences. Components read these directly; the map's layers
	 *  derive their MapLibre paint from them, so edits apply to the map live. */
	prefs = $state<MapPrefs>({
		layers: { ...readJson<Partial<MapPrefs> | null>(PREFS_KEY, null)?.layers }
	});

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

	private persist(): void {
		writeJson(PREFS_KEY, this.prefs);
	}
}

export const prefsStore = new PreferencesStore();
