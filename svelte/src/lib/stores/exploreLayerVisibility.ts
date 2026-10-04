// Per-project input-layer visibility on the analysis map, persisted to localStorage so a
// user's show/hide selection survives navigation + reload. This is display
// state, NOT project config — it never touches the project draft/snapshot.
//
// Keyed by project id; layers are identified by their stable `type_slug`, so a
// rebuild that adds layers leaves existing choices intact (a layer with no saved
// flag falls back to its `default_visible`). Plain synchronous localStorage —
// no runes/effects, so persistence never depends on effect scheduling.
import { readJson, writeJson } from './_localStore';

// v2 resets the former "region-only" defaults once. Existing v1 blobs contain
// false values that were auto-persisted on first load, so retaining that key
// would make the new all-layers-visible policy ineffective for current users.
const KEY = 'ghsci_explore_layers_v2';

/** `{ [projectId]: { [type_slug]: visible } }` */
type VisibilityBlob = Record<string, Record<string, boolean>>;

function readBlob(): VisibilityBlob {
	return readJson<VisibilityBlob>(KEY, {});
}

/** Saved show/hide flags for a project's layers (by `type_slug`); `{}` when none. */
export function loadLayerVisibility(projectId: string): Record<string, boolean> {
	if (!projectId) return {};
	return readBlob()[projectId] ?? {};
}

/** Persist a project's full visibility map, merged into the per-project blob. */
export function saveLayerVisibility(projectId: string, map: Record<string, boolean>): void {
	if (!projectId) return;
	const blob = readBlob();
	blob[projectId] = map;
	writeJson(KEY, blob);
}
