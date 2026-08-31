// The one prop every Analysis panel receives.
//
// This is the seam that makes panels independent: a panel declares
// `{ workspace }: { workspace: AnalysisWorkspace }` and reads only the fields it
// needs. Adding a panel that reads something new means adding a field here — it
// never changes an existing panel's signature, and it never touches the rail.
//
// It is an INTERFACE, not a class, deliberately. The page already derives all of
// this (`metrics`, `scale`, `metricLabel`, …) via `$derived`; a class would
// mean duplicating ~200 lines of derivation to own the same values. Instead the
// page satisfies this shape with an object of GETTERS, which stay reactive
// because each access re-reads the underlying `$derived`.
//
// Two fields are shared with the page rather than owned by a panel, and that is
// why they are here: `scale` is painted by the map and the floating legend as
// well as read by the statistics panel, and `layers` is mutated by reference
// through LayerPanel's `bind:checked`.
import type { Component } from 'svelte';
import type { ChoroplethScale } from '$lib/choropleth';
import type { IndicatorListItem } from '$lib/api/indicators';
import type { LayerManifestEntry } from '$lib/api/layers';
import type { PickableMetric } from '$lib/components/analysis/indicatorModel';
import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';

export type VisibleLayer = LayerManifestEntry & { visible: boolean };

export type AnalysisWorkspace = {
	/** The open project — panels that deep-link or export need it. */
	readonly projectId: string;

	// --- indicator selection -------------------------------------------------
	/** The published catalog joined to this project's results, in the backend's
	 *  order (topic, then label). One entry per concept, not per slug. */
	readonly metrics: PickableMetric[];
	/** Metric key currently selected, or null before the first resolve. */
	readonly selectedFamilyKey: string | null;
	/** The selected metric, or null — carries its copy and its two surfaces. */
	readonly selectedMetric: PickableMetric | null;
	/** The catalog item actually painted — carries grain, unit, result_set_id. */
	readonly selectedItem: IndicatorListItem | null;
	/** Indicators are being replaced right now. Panels keep their shape and mark
	 *  what is being computed rather than emptying — the object the user selects
	 *  with must not disappear just because its output is momentarily withheld. */
	readonly recomputing: boolean;
	selectFamily(key: string | null): void;
	/** Whether the indicator surface is painted. The selected indicator and its
	 *  visibility are separate facts — hiding it is how you read the input layers
	 *  it was computed from without losing your place in the catalog. */
	readonly indicatorVisible: boolean;
	setIndicatorVisible(visible: boolean): void;

	// --- the readout ---------------------------------------------------------
	readonly metricLabel: string;
	/** The unit as a reader-facing phrase ("% with access"), never a catalog token.
	 *  Panels and the map tooltip print this straight, so a raw `percent_0_100` here
	 *  would surface verbatim under every hovered feature. */
	readonly metricUnit: string;
	/** A newer metric's values are still loading; the previous frame stays painted. */
	readonly metricLoading: boolean;
	/** The selected metric's city figure, READ from its stored region-grain result —
	 *  never recomputed here. Null when the metric has no city figure, or its result
	 *  has not arrived. `basisNote` states how the pipeline formed it, which is what
	 *  the City summary shows in place of a row count. */
	readonly cityValue: {
		value: number;
		label: string;
		unitLabel: string;
		basisNote: string;
	} | null;
	/** Per-feature values behind the painted frame, for the chart and stats. */
	readonly values: number[];
	/** Shared with the map and the legend — see the note above. */
	readonly scale: ChoroplethScale;
	/** Map↔chart link + chart controls. */
	readonly selection: ResultsSelection;

	// --- input layers --------------------------------------------------------
	/** Mutated in place by LayerPanel's `bind:checked` — see the note above. */
	readonly layers: VisibleLayer[];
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
};
