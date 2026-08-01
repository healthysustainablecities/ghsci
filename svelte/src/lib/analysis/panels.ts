// The Analysis rail registry. Adding a panel = add one entry here + one component
// that takes `{ workspace }`. Nothing else in the app changes — not the rail, not
// the store, not a sibling panel.
//
// Mirrors `lib/nav/sections.ts` and `lib/settings/sections.ts`: a flat literal
// array of plain objects, consumed with `{#each}` and a stable key.
//
// `id` is the persistence key (`stores/analysisPanels.svelte.ts`). Never reuse or
// rename one — it outlives labels and ordering, and a rename silently resets
// every user's open/closed state. Order here is the order on screen, in both the
// expanded rail and the collapsed icon strip.
import { ChartColumn, Layers, ListFilter } from '@lucide/svelte';
import type { AnalysisPanel } from '$lib/state/analysisWorkspace';
import IndicatorCatalogPanel from '$lib/components/analysis/panels/IndicatorCatalogPanel.svelte';
import SummaryStatisticsPanel from '$lib/components/analysis/panels/SummaryStatisticsPanel.svelte';
import MapLayersPanel from '$lib/components/analysis/panels/MapLayersPanel.svelte';

export const analysisPanelRegistry: AnalysisPanel[] = [
	{
		id: 'catalog',
		label: 'Indicator catalog',
		icon: ListFilter,
		component: IndicatorCatalogPanel,
		defaultOpen: true
	},
	{
		id: 'statistics',
		label: 'Summary statistics',
		icon: ChartColumn,
		component: SummaryStatisticsPanel,
		defaultOpen: true
	},
	{
		id: 'layers',
		label: 'Map layers',
		icon: Layers,
		component: MapLayersPanel,
		// Closed by default: results are the subject, inputs are context you opt into.
		defaultOpen: false
	}
];
