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

/** `{ [projectId]: { [layerId]: visible } }` */
type VisibilityBlob = Record<string, Record<string, boolean>>;

function readBlob(): VisibilityBlob {
	return readJson<VisibilityBlob>(KEY, {});
}

/** Saved show/hide flags for a project's layers (by layer `id`); `{}` when none. */
export function loadLayerVisibility(projectId: string): Record<string, boolean> {
	if (!projectId) return {};
	return readBlob()[projectId] ?? {};
}

// Which whole-city layer is drawn when several are on (`layers/surfaces.ts`): the
// one switched on last. A second key, so the visibility blobs already saved stay
// as they are.
const TOP_KEY = 'ghsci_explore_top_surface_v1';

/** The surface a project last had on top, by `id`; null when none is saved. */
export function loadTopSurface(projectId: string): string | null {
	return readJson<Record<string, string>>(TOP_KEY, {})[projectId] ?? null;
}

export function saveTopSurface(projectId: string, layerId: string | null): void {
	if (!projectId) return;
	const blob = readJson<Record<string, string>>(TOP_KEY, {});
	if (layerId) blob[projectId] = layerId;
	else delete blob[projectId];
	writeJson(TOP_KEY, blob);
}

/** Persist a project's full visibility map, merged into the per-project blob. */
export function saveLayerVisibility(projectId: string, map: Record<string, boolean>): void {
	if (!projectId) return;
	const blob = readBlob();
	blob[projectId] = map;
	writeJson(KEY, blob);
}

// Which categories of a categorised layer (the POIs) are unticked, per project and
// layer. A second key, like the top surface, so the visibility blobs stay as they are.
const HIDDEN_KEY = 'ghsci_explore_hidden_categories_v1';

export function loadHiddenCategories(projectId: string): Record<string, string[]> {
	return readJson<Record<string, Record<string, string[]>>>(HIDDEN_KEY, {})[projectId] ?? {};
}

export function saveHiddenCategories(projectId: string, hidden: Record<string, string[]>): void {
	if (!projectId) return;
	const blob = readJson<Record<string, Record<string, string[]>>>(HIDDEN_KEY, {});
	blob[projectId] = hidden;
	writeJson(HIDDEN_KEY, blob);
}
