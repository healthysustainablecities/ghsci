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
// pure paint builders in `$lib/components/explore/paint` (the primary consumer);
// this store just wraps them in reactive state + persistence.
import {
	DEFAULT_PREFS,
	type LayerStyleOverride,
	type MapPrefs
} from '$lib/components/explore/paint';

const PREFS_KEY = 'ghsci_map_prefs';

/** An older blob may carry the pre-Rev3 shape (global scalars + a flat
 *  `layerColors` map). We only carry colors forward; the old global sizes/opacities
 *  are dropped (they become per-layer catalog defaults). */
interface LegacyPrefs {
	zoomScaling?: boolean;
	palette?: string;
	classification?: MapPrefs['classification'];
	layerColors?: Record<string, string>;
	layers?: Record<string, LayerStyleOverride>;
}

/** Normalize any stored blob (current or legacy) into the current shape. */
function migrate(parsed: LegacyPrefs): MapPrefs {
	const layers: Record<string, LayerStyleOverride> = {};
	// Legacy: a flat per-layer color map → per-layer style with just a color.
	for (const [slug, color] of Object.entries(parsed.layerColors ?? {})) {
		layers[slug] = { color };
	}
	// Current: full per-layer overrides (merge over any migrated color).
	for (const [slug, style] of Object.entries(parsed.layers ?? {})) {
		layers[slug] = { ...layers[slug], ...style };
	}
	return {
		zoomScaling: parsed.zoomScaling ?? DEFAULT_PREFS.zoomScaling,
		palette: parsed.palette ?? DEFAULT_PREFS.palette,
		classification: parsed.classification ?? DEFAULT_PREFS.classification,
		layers
	};
}

export class PreferencesStore {
	/** The live preferences. Components read these directly; the Explore layers
	 *  derive their MapLibre paint from them, so edits apply to the map live. */
	prefs = $state<MapPrefs>({ ...DEFAULT_PREFS, layers: {} });

	constructor() {
		// SSR render: keep defaults; all persistence is browser-only.
		if (typeof window === 'undefined') return;

		const raw = localStorage.getItem(PREFS_KEY);
		if (raw) {
			try {
				this.prefs = migrate(JSON.parse(raw) as LegacyPrefs);
			} catch (e) {
				console.error('Failed to parse map preferences:', e);
			}
		}
	}

	/** Toggle zoom-scaling (geometry grows with zoom vs. a fixed pixel size). */
	setZoomScaling(on: boolean): void {
		this.prefs.zoomScaling = on;
		this.persist();
	}

	/** Set the choropleth colour palette id (see `palettes.ts`). */
	setPalette(id: string): void {
		this.prefs.palette = id;
		this.persist();
	}

	/** Patch the global choropleth classification (method and/or class count).
	 *  Applies to every choropleth (Explore + Results) unless a per-layer override
	 *  narrows it; classification is computed client-side, so this repaints live. */
	setClassification(patch: Partial<MapPrefs['classification']>): void {
		this.prefs.classification = { ...this.prefs.classification, ...patch };
		this.persist();
	}

	/** Merge a per-layer style patch (color / size / opacity) for `typeSlug`. */
	setLayerStyle(typeSlug: string, patch: Partial<LayerStyleOverride>): void {
		this.prefs.layers[typeSlug] = { ...this.prefs.layers[typeSlug], ...patch };
		this.persist();
	}

	/** Clear ONE override key for a layer; drop the layer entry if it becomes empty
	 *  (so the layer falls fully back to its catalog defaults). */
	clearLayerStyle(typeSlug: string, key: keyof LayerStyleOverride): void {
		const entry = this.prefs.layers[typeSlug];
		if (!entry) return;
		delete entry[key];
		if (Object.keys(entry).length === 0) delete this.prefs.layers[typeSlug];
		this.persist();
	}

	/** Revert a single layer to its catalog defaults. */
	resetLayer(typeSlug: string): void {
		delete this.prefs.layers[typeSlug];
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
		if (typeof window === 'undefined') return;
		try {
			localStorage.setItem(PREFS_KEY, JSON.stringify(this.prefs));
		} catch (e) {
			console.warn('LocalStorage quota exceeded; preferences not saved.', e);
		}
	}
}

export const prefsStore = new PreferencesStore();
