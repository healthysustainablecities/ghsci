// The one prop the Analysis side panel's indicators and downloads receive. The areas
// panel takes its own controller (`areasController.svelte.ts`).
//
// This is the seam that makes panels independent: a panel declares
// `{ workspace }: { workspace: AnalysisWorkspace }` and reads only the fields it
// needs. Adding a panel that reads something new means adding a field here — it
// never changes an existing panel's signature.
//
// It is an INTERFACE, not a class, deliberately. Focused Svelte 5 controllers
// own the result and layer state machines; the route composes their reactive
// getters into this panel-facing capability boundary without copying state.
//
// One field is shared with the page rather than owned by a panel, and that is
// why it is here: `layers` is mutated by reference through GroupedLayers'
// `bind:checked`.
import type { LayerManifestEntry } from '#lib/api/layers.js';
import type { WorkspaceReports } from '#lib/api/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

export type VisibleLayer = LayerManifestEntry & {
	visible: boolean;
	/** When it was last switched on in this visit (`layers/surfaces.ts`). */
	shownAt?: number;
	/** Category ids unticked in the layer's checklist (the POIs). */
	hiddenCategories?: string[];
};

export type AnalysisWorkspace = {
	/** The open project — the Download tool builds its links from it. */
	readonly projectId: string;

	// --- indicator selection -------------------------------------------------
	/** The published catalog joined to this project's results, in the backend's
	 *  order (topic, then label). One entry per concept, not per slug. */
	readonly metrics: PickableMetric[];
	/** Metric key currently selected, or null before the first resolve. */
	readonly selectedFamilyKey: string | null;
	/** Indicators computed so far while an indicator run is in flight, else null.
	 *  Results publish together once every step is done; this is what the
	 *  indicator panel shows until then. */
	readonly indicatorProgress: { done: number; total: number } | null;
	/** While indicators compute: the picker's topics, with how many metrics each
	 *  will offer once the set publishes. Empty until the scheduled steps load. */
	readonly upcomingTopics: { topic: string; label: string; count: number }[];
	selectFamily(key: string | null): void;

	// --- input layers --------------------------------------------------------
	/** Mutated in place by GroupedLayers' `bind:checked` — see the note above. */
	readonly layers: VisibleLayer[];
	/** Whether a result is drawn over every input layer; the panel then opens no
	 *  legend for a surface under it. */
	readonly resultAbove: boolean;

	// --- reports -------------------------------------------------------------
	/** The project's rendered reports, one PDF per language, and whether they are
	 *  up to date (the workspace manifest's `reports`). */
	readonly reports: Required<WorkspaceReports>;
	/** Makes the report again from the published results: only the report step. */
	updateReport(): void;

	// --- the run in flight ---------------------------------------------------
	/** A run is in flight. Panels start nothing meanwhile: the server refuses a
	 *  second run while one is active. */
	readonly runActive: boolean;
	/** The phases the run in flight will reach but has not started, by key. */
	readonly pendingPhases: readonly string[];
};
