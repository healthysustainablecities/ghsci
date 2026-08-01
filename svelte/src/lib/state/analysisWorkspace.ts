// The one prop every Analysis panel receives.
//
// This is the seam that makes panels independent: a panel declares
// `{ workspace }: { workspace: AnalysisWorkspace }` and reads only the fields it
// needs. Adding a panel that reads something new means adding a field here — it
// never changes an existing panel's signature, and it never touches the rail.
//
// It is an INTERFACE, not a class, deliberately. The page already derives all of
// this (`catalogGroups`, `scale`, `metricLabel`, …) via `$derived`; a class would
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
import type { MetricCardGroup } from '$lib/components/indicators/logical';
import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';

export type VisibleLayer = LayerManifestEntry & { visible: boolean };

export type GrainOption = { grain: string; item: IndicatorListItem };

export type AnalysisWorkspace = {
	/** The open project — panels that deep-link or export need it. */
	readonly projectId: string;

	// --- indicator selection -------------------------------------------------
	/** Catalog families, already joined to per-slug computed status. */
	readonly catalogGroups: MetricCardGroup[];
	/** Metric-family key currently painted, or null before the first resolve. */
	readonly selectedFamilyKey: string | null;
	/** Grains available for the selected family (empty when only one). */
	readonly grainOptions: GrainOption[];
	/** The catalog item actually painted — carries grain, unit, result_set_id. */
	readonly selectedItem: IndicatorListItem | null;
	/** Per-slug task status while a run is in flight; null when idle. */
	readonly live: Map<string, string> | null;
	selectFamily(key: string | null): void;
	selectGrain(grain: string): void;

	// --- the readout ---------------------------------------------------------
	readonly metricLabel: string;
	readonly metricUnit: string;
	readonly metricCaption: string;
	/** Region grain is a single city value — a KPI, not a choropleth. */
	readonly isRegion: boolean;
	readonly regionValue: number | null;
	readonly regionLoading: boolean;
	/** A newer metric's values are still loading; the previous frame stays painted. */
	readonly metricLoading: boolean;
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
 *  Mirrors `lib/nav/sections.ts`: a flat literal array of plain objects, one
 *  helper beside it, consumers `{#each}` it with a stable key. Adding a panel is
 *  one entry here plus one component — nothing else in the app changes. */
export type AnalysisPanel = {
	/** Stable key for persisted open/closed state. Never reuse or rename: the id
	 *  outlives labels and ordering, and a rename silently resets a user's state. */
	id: string;
	/** Shown as the panel header, and as its tooltip in the collapsed rail. */
	label: string;
	/** @lucide/svelte — the collapsed rail is icon-only, so every panel needs one. */
	icon: Component;
	/** The body. Receives the workspace and nothing else. */
	component: Component<{ workspace: AnalysisWorkspace }>;
	/** Open on first visit, before the user has expressed a preference. */
	defaultOpen: boolean;
};
