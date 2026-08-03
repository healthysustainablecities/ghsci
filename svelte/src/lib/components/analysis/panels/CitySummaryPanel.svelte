<script lang="ts">
	// City-level interpretation of the selected map surface. The aggregation method
	// is explicit: until a population-weight vector is published with result values,
	// this is an unweighted mean across the selected grid cells or sample points.
	import { compact } from '$lib/utils';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	const summary = $derived.by(() => {
		const values = workspace.values.filter(Number.isFinite);
		if (values.length === 0) return null;
		return {
			mean: values.reduce((sum, value) => sum + value, 0) / values.length,
			count: values.length
		};
	});
	const unitLabel = $derived(
		workspace.selectedItem?.result_grain === 'sample_point' ? 'sample points' : 'grid cells'
	);
</script>

<div class="min-w-0" data-testid="city-summary-panel">
	{#if workspace.recomputing}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Indicator output is temporarily unavailable.
		</p>
	{:else if !workspace.selectedItem}
		<p class="text-muted-foreground py-4 text-center text-xs">
			Select an indicator to view its city summary.
		</p>
	{:else if workspace.metricLoading}
		<div class="space-y-3 rounded-lg border p-4">
			<Skeleton class="h-4 w-36" />
			<Skeleton class="h-9 w-24" />
			<Skeleton class="h-3 w-48" />
		</div>
	{:else if summary}
		<div class="bg-card rounded-lg border p-4">
			<p class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
				Citywide estimate
			</p>
			<div class="mt-1 flex items-baseline gap-1.5">
				<span class="text-3xl font-semibold tabular-nums">{compact(summary.mean)}</span>
				{#if workspace.metricUnit}
					<span class="text-muted-foreground text-xs">{workspace.metricUnit}</span>
				{/if}
			</div>
			<p class="text-muted-foreground mt-2 text-xs">
				Unweighted mean across {summary.count.toLocaleString()}
				{unitLabel}.
			</p>
		</div>
	{:else}
		<p class="text-muted-foreground py-4 text-center text-xs">
			No values are available for a city summary.
		</p>
	{/if}
</div>
