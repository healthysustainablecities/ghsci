// The one prop every Analysis panel receives.
//
// This is the seam that makes panels independent: a panel declares
// `{ workspace }: { workspace: AnalysisWorkspace }` and reads only the fields it
// needs. Adding a panel that reads something new means adding a field here — it
// never changes an existing panel's signature, and it never touches the rail.
//
// It is an INTERFACE, not a class, deliberately. Focused Svelte 5 controllers
// own the result and layer state machines; the route composes their reactive
// getters into this panel-facing capability boundary without copying state.
//
// One field is shared with the page rather than owned by a panel, and that is
// why it is here: `layers` is mutated by reference through GroupedLayers'
// `bind:checked`.
import type { Component } from 'svelte';
import type { AreaMeasure, AreaRow } from '#lib/components/analysis/areaModel.js';
import type { AreaSummary } from '#lib/api/areaSummary.js';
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
	 *  Results publish together once every step is done; this is what the rail
	 *  shows until then. */
	readonly indicatorProgress: { done: number; total: number } | null;
	/** While indicators compute: the picker's topics, with how many metrics each
	 *  will offer once the set publishes. Empty until the scheduled steps load. */
	readonly upcomingTopics: { topic: string; label: string; count: number }[];
	selectFamily(key: string | null): void;

	// --- custom areas --------------------------------------------------------
	/** The measures an area can be read by, in catalog order. */
	readonly areaMeasures: AreaMeasure[];
	/** The measure chosen, or null: the map then shows the grid. */
	readonly areaMeasure: AreaMeasure | null;
	/** One row per area for that measure, best first; in file order without one.
	 *  Empty for a project without areas. */
	readonly areaRows: AreaRow[];
	/** The areas' polygons overlap, so the map draws outlines. */
	readonly areasOverlap: boolean;
	/** Why the areas' residents do not add up to the city's, null when they do
	 *  (the server's `shortfall`); the two head counts, null where not recorded.
	 *  Null for a project without areas. */
	readonly areasAddUp: {
		shortfall: AreaSummary['shortfall'];
		areas: number | null;
		city: number | null;
	} | null;
	selectAreaMeasure(slug: string | null): void;
	/** Every figure of every area, one row each. */
	areaCsv(): string;

	// --- input layers --------------------------------------------------------
	/** Mutated in place by GroupedLayers' `bind:checked` — see the note above. */
	readonly layers: VisibleLayer[];
	/** The result drawn over every input layer, by name, while it shows; else null.
	 *  A surface under it says so in the panel. */
	readonly surfaceAbove: string | null;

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

/** One entry in the Analysis rail.
 *
 *  Mirrors `lib/settings/sections.ts`: a flat literal array of plain objects, one
 *  helper beside it, consumers `{#each}` it with a stable key. Adding a panel is
 *  one entry here plus one component — nothing else in the app changes. */
export type AnalysisPanel = {
	/** Stable key for persisted active-tool state. Never reuse or rename: the id
	 *  outlives labels and ordering, and a rename silently resets a user's state. */
	id: string;
	/** Shown as the panel header, and as its tooltip in the collapsed rail. */
	label: string;
	/** @lucide/svelte — the collapsed rail is icon-only, so every panel needs one. */
	icon: Component;
	/** The body. Receives the workspace and nothing else. */
	component: Component<{ workspace: AnalysisWorkspace }>;
	/** Artifact capability predicate. False means the tool is absent, not disabled. */
	isAvailable(workspace: AnalysisWorkspace): boolean;
};
