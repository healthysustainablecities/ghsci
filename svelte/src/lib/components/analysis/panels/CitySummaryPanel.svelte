<script lang="ts">
	// The selected metric's city figure, READ from the pipeline's own region-grain
	// result. This panel used to average the painted grid in the browser and label it
	// "Citywide estimate" — an unweighted mean over map squares, which counts a sparse
	// cell the same as a dense one and disagreed with the population-weighted number
	// the pipeline had already computed and stored. One quantity, one formula, one
	// place: aggregation belongs to the compute layer, this tier only formats.
	import { compact } from '$lib/utils';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
</script>

<div class="min-w-0" data-testid="city-summary-panel">
	{#if workspace.recomputing}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Indicator output is temporarily unavailable.
		</p>
	{:else if !workspace.selectedMetric}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Select an indicator to view its city summary.
		</p>
	{:else if workspace.selectedMetric.kpi && !workspace.cityValue}
		<div class="space-y-3 rounded-lg border p-4">
			<Skeleton class="h-4 w-36" />
			<Skeleton class="h-9 w-24" />
			<Skeleton class="h-3 w-48" />
		</div>
	{:else if workspace.cityValue}
		<!-- A well, not a card: this sits INSIDE the rail, which is itself `bg-card`,
			 so a second card here would be the same colour on the same colour with a
			 border doing all the work. `muted` is the passive fill for exactly this. -->
		<div class="bg-muted rounded-lg border p-4">
			<p class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
				Citywide estimate
			</p>
			<div class="mt-1 flex items-baseline gap-1.5">
				<span class="text-3xl font-semibold tabular-nums" data-testid="city-value">
					{compact(workspace.cityValue.value)}
				</span>
				<span class="text-muted-foreground text-xs">{workspace.cityValue.unitLabel}</span>
			</div>
			<!-- How the number was formed, not how many rows went into it. A count was the
				 loosest of four competing definitions and told the reader nothing about
				 whether people or map squares were being averaged. -->
			<p class="text-muted-foreground mt-2 text-xs">{workspace.cityValue.basisNote}</p>
		</div>
	{:else}
		<!-- A metric with no city figure is a real state. Substituting an average of the
			 map surface is exactly the wrong number this panel stopped showing. -->
		<p class="text-muted-foreground py-4 text-center text-xs">
			This indicator has no citywide figure — it is published for the map only.
		</p>
	{/if}
</div>
