// Per-project input-layer visibility on the analysis map, persisted to localStorage so a
// user's show/hide selection survives navigation + reload. This is display
// state, NOT project config — it never touches the project draft/snapshot.
//
// Keyed by project id; layers are identified by their manifest `id`, so a rebuild
// that adds layers leaves existing choices intact. A layer with no saved flag takes
// its default (`seedAnalysisLayers`); a saved id that is no layer is ignored. Plain
// synchronous localStorage: no runes/effects, so persistence never depends on effect
// scheduling.
import { readJson, writeJson } from './_localStore';

// v2 resets the former "region-only" defaults once. Existing v1 blobs contain
// false values that were auto-persisted on first load, so retaining that key
// would make the new all-layers-visible policy ineffective for current users.
const KEY = 'ghsci_explore_layers_v2';

/** One value per project under `key`; `null` forgets a project's. */
function perProject<T>(key: string) {
	const read = () => readJson<Record<string, T>>(key, {});
	return {
		load: (projectId: string): T | undefined => read()[projectId],
		save(projectId: string, value: T | null): void {
			if (!projectId) return;
			const blob = read();
			if (value === null) delete blob[projectId];
			else blob[projectId] = value;
			writeJson(key, blob);
		}
	};
}

const visibility = perProject<Record<string, boolean>>(KEY);

/** Saved show/hide flags for a project's layers (by layer `id`); `{}` when none. */
export const loadLayerVisibility = (projectId: string): Record<string, boolean> =>
	visibility.load(projectId) ?? {};

/** Persist a project's full visibility map. */
export const saveLayerVisibility = (projectId: string, map: Record<string, boolean>): void =>
	visibility.save(projectId, map);

// Which whole-city layer is drawn when several are on (`layers/surfaces.ts`): the
// one switched on last. A second key, so the visibility blobs already saved stay
// as they are.
const topSurface = perProject<string>('ghsci_explore_top_surface_v1');

/** The surface a project last had on top, by `id`; null when none is saved. */
export const loadTopSurface = (projectId: string): string | null =>
	topSurface.load(projectId) ?? null;

export const saveTopSurface = (projectId: string, layerId: string | null): void =>
	topSurface.save(projectId, layerId);

// Which categories of a categorised layer (the POIs) are unticked, per project and
// layer.
const hiddenCategories = perProject<Record<string, string[]>>('ghsci_explore_hidden_categories_v1');

export const loadHiddenCategories = (projectId: string): Record<string, string[]> =>
	hiddenCategories.load(projectId) ?? {};

export const saveHiddenCategories = (projectId: string, hidden: Record<string, string[]>): void =>
	hiddenCategories.save(projectId, hidden);
