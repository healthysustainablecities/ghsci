// The Analysis rail registry. Adding a panel = add one entry here + one component
// that takes `{ workspace }`. Nothing else in the app changes — not the rail, not
// the store, not a sibling panel.
//
// Mirrors `lib/settings/sections.ts`: a flat literal
// array of plain objects, consumed with `{#each}` and a stable key.
//
// `id` is the persistence key (`stores/analysisPanels.svelte.ts`). Never reuse or
// rename one — it outlives labels and ordering, and a rename silently resets
// every user's open/closed state. Order here is the order on screen, in both the
// expanded rail and the collapsed icon strip.
import { Layers, ListTree, MapPinned } from '@lucide/svelte';
import { panelAvailability } from '#lib/analysis/panelAvailability.js';
import type { AnalysisPanel } from '#lib/analysis/workspace.js';
import CitySummaryPanel from '#lib/components/analysis/panels/CitySummaryPanel.svelte';
import IndicatorsPanel from '#lib/components/analysis/panels/IndicatorsPanel.svelte';
import MapLayersPanel from '#lib/components/analysis/panels/MapLayersPanel.svelte';

export const analysisPanelRegistry: AnalysisPanel[] = [
	{
		id: 'city-summary',
		label: 'City summary',
		icon: MapPinned,
		component: CitySummaryPanel,
		isAvailable: panelAvailability['city-summary']
	},
	{
		id: 'layers',
		label: 'Input layers',
		icon: Layers,
		component: MapLayersPanel,
		isAvailable: panelAvailability.layers
	},
	// Last, so it is never the tool the rail falls back to: the compact picker
	// above the panels is the default way to choose; this list is on demand.
	{
		id: 'indicators',
		label: 'Indicators',
		icon: ListTree,
		component: IndicatorsPanel,
		isAvailable: panelAvailability.indicators
	}
];
