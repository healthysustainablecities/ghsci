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
// expanded rail and the collapsed icon strip. Labels are getters: a message
// resolves when read, once the app's language is known.
import { Download, Layers, ListTree, Shapes } from '@lucide/svelte';
import { panelAvailability } from '#lib/analysis/panelAvailability.js';
import type { AnalysisPanel } from '#lib/analysis/workspace.js';
import AreasPanel from '#lib/components/analysis/panels/AreasPanel.svelte';
import GroupedDownloads from '#lib/components/analysis/panels/GroupedDownloads.svelte';
import IndicatorsPanel from '#lib/components/analysis/panels/IndicatorsPanel.svelte';
import MapLayersPanel from '#lib/components/analysis/panels/MapLayersPanel.svelte';
import * as m from '#lib/paraglide/messages.js';

export const analysisPanelRegistry: AnalysisPanel[] = [
	// First: the list is where an indicator is chosen.
	{
		id: 'indicators',
		get label() {
			return m.analysis_tool_indicators();
		},
		icon: ListTree,
		component: IndicatorsPanel,
		isAvailable: panelAvailability.indicators
	},
	{
		id: 'areas',
		get label() {
			return m.analysis_tool_areas();
		},
		icon: Shapes,
		component: AreasPanel,
		isAvailable: panelAvailability.areas
	},
	{
		id: 'layers',
		get label() {
			return m.analysis_tool_layers();
		},
		icon: Layers,
		component: MapLayersPanel,
		isAvailable: panelAvailability.layers
	},
	{
		id: 'download',
		get label() {
			return m.analysis_tool_download();
		},
		icon: Download,
		component: GroupedDownloads,
		isAvailable: panelAvailability.download
	}
];
