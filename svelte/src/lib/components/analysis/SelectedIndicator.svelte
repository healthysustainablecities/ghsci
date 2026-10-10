<script lang="ts">
	// What the map is showing: the selected indicator, what it measures, its unit
	// and the surface it is read at, with show/hide and export. Choosing one is the
	// Indicators list's job, so this sits above every tool and only reports.
	import { Grid2x2, Grid2x2X } from '@lucide/svelte';
	import ExportMenu from '#lib/components/results/ExportMenu.svelte';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
</script>

<div class="space-y-1.5" data-testid="selected-indicator">
	<div class="flex items-center justify-between gap-2">
		<span class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
			Indicator
		</span>
		{#if workspace.selectedMetric?.paint}
			<button
				type="button"
				aria-pressed={!workspace.indicatorVisible}
				aria-label={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
				title={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
				data-testid="indicator-visibility"
				onclick={() => workspace.setIndicatorVisible(!workspace.indicatorVisible)}
				class="text-muted-foreground hover:text-accent-foreground focus-visible:ring-ring -my-1 rounded p-1 transition-colors focus-visible:ring-2 focus-visible:outline-none"
			>
				{#if workspace.indicatorVisible}
					<Grid2x2 class="size-3.5" />
				{:else}
					<Grid2x2X class="size-3.5" />
				{/if}
			</button>
		{/if}
	</div>
	{#if workspace.selectedMetric}
		<p class="text-sm font-medium">{workspace.selectedMetric.label}</p>
		<!-- The plain-language summary, then the unit and the surface it is read at;
			 the legend shows the label only. -->
		<p class="text-muted-foreground text-xs">{workspace.selectedMetric.summary}</p>
		<p class="text-muted-foreground text-[11px]">
			{workspace.selectedMetric.paint?.unitLabel ?? workspace.selectedMetric.unitLabel}
			{#if workspace.selectedMetric.paint}
				· {workspace.selectedMetric.paint.grainLabel}
			{:else}
				<!-- The City profile metrics (area, population, intersections) exist at
					 region grain only. Picking one blanks the map, which read as a failure
					 until this said why; the number is in the City summary tool. -->
				· Whole-city figure only, nothing to paint on the map
			{/if}
		</p>
	{:else}
		<p class="text-muted-foreground text-xs">Choose one from the Indicators list.</p>
	{/if}
	{#if workspace.selectedItem}
		<ExportMenu
			projectId={workspace.projectId}
			resultSetId={workspace.selectedItem.result_set_id}
		/>
	{/if}
	<!-- While indicators compute, the rail's progress block above says this. -->
	{#if workspace.indicatorStatus === 'updating' && !workspace.indicatorProgress}
		<p class="text-muted-foreground text-[11px]" role="status">
			Updating · showing the last published results
		</p>
	{:else if workspace.indicatorStatus === 'stale'}
		<p class="text-muted-foreground text-[11px]">Results are out of date</p>
	{:else if workspace.indicatorStatus === 'failed'}
		<p class="text-muted-foreground text-[11px]">
			Latest update failed · showing published results
		</p>
	{/if}
</div>
