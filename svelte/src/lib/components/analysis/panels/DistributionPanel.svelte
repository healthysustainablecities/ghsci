<script lang="ts">
	// Spatial distribution for the selected map grain. Citywide aggregation lives
	// in CitySummaryPanel; this panel intentionally contains no KPI scorecard.
	import DistributionChart from '$lib/components/results/DistributionChart.svelte';
	import ExportMenu from '$lib/components/results/ExportMenu.svelte';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import type { AnalysisWorkspace } from '$lib/analysis/workspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
</script>

<div class="min-w-0 space-y-3" data-testid="distribution-panel" aria-busy={workspace.metricLoading}>
	{#if workspace.recomputing}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Indicator output is temporarily unavailable.
		</p>
	{:else if !workspace.selectedItem}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Select an indicator to view its spatial distribution.
		</p>
	{:else}
		<!-- Label, then the plain-language summary, then the unit and the surface it is
			 read at. The summary is the one place the full sentence lands — the picker
			 truncates it to a single line. -->
		<div class="space-y-1">
			<p class="text-sm font-medium">{workspace.metricLabel}</p>
			{#if workspace.selectedMetric}
				<p class="text-muted-foreground text-xs">{workspace.selectedMetric.summary}</p>
				<p class="text-muted-foreground text-[11px]">
					<!-- The distribution is over the painted (grid) values, so the
					     paint surface's own phrase — the family phrase describes the
					     regional share for the access metrics. -->
					{workspace.selectedMetric.paint?.unitLabel ?? workspace.selectedMetric.unitLabel}
					{#if workspace.selectedMetric.paint}
						· {workspace.selectedMetric.paint.grainLabel}
					{/if}
				</p>
			{/if}
		</div>

		{#if workspace.metricLoading}
			<div class="rounded-lg border p-3">
				<div class="flex h-32 items-end gap-1">
					<Skeleton class="h-16 flex-1 rounded-sm" />
					<Skeleton class="h-24 flex-1 rounded-sm" />
					<Skeleton class="h-20 flex-1 rounded-sm" />
					<Skeleton class="h-12 flex-1 rounded-sm" />
					<Skeleton class="h-8 flex-1 rounded-sm" />
				</div>
			</div>
		{:else}
			<DistributionChart
				values={workspace.values}
				scale={workspace.scale}
				selection={workspace.selection}
				kind={workspace.selection.chartKind}
				bins={workspace.selection.binCount}
				axisScale={workspace.selection.axisScale}
			/>
			{#if workspace.selection.selectedResultSetId}
				<div class="border-t pt-3">
					<ExportMenu
						projectId={workspace.projectId}
						resultSetId={workspace.selection.selectedResultSetId}
					/>
				</div>
			{/if}
		{/if}
	{/if}
</div>
