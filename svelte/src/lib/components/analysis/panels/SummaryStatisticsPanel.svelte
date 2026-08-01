<script lang="ts">
	// Panel: everything about the SELECTED indicator — grain, headline value,
	// distribution, benchmark, export.
	//
	// Extracted from the ~205 lines that were inline in the route. It reads the
	// workspace and owns nothing the map needs: `scale` and `values` stay on the
	// page because the map and the floating legend paint from the same objects.
	import { GRAIN_LABELS } from '$lib/components/indicators/families';
	import BenchmarkCard from '$lib/components/results/BenchmarkCard.svelte';
	import DistributionChart from '$lib/components/results/DistributionChart.svelte';
	import ExportMenu from '$lib/components/results/ExportMenu.svelte';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { Spinner } from '$lib/components/ui/spinner';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	const CHART_KINDS = [
		{ k: 'hist', label: 'Bars' },
		{ k: 'violin', label: 'Violin' }
	] as const;
	const AXIS_SCALES = [
		{ k: 'linear', label: 'Lin' },
		{ k: 'log', label: 'Log' }
	] as const;

	const chartKind = $derived(workspace.selection.chartKind);
	const axisScale = $derived(workspace.selection.axisScale);
	const binCount = $derived(workspace.selection.binCount);

	function formatKpi(v: number | null): string {
		if (v === null || !Number.isFinite(v)) return '—';
		return Math.abs(v) >= 1000
			? v.toLocaleString(undefined, { maximumFractionDigits: 0 })
			: v.toLocaleString(undefined, { maximumFractionDigits: 2 });
	}
</script>

<div class="min-w-0 space-y-3">
	{#if workspace.grainOptions.length > 1}
		<div class="flex gap-0.5 rounded-md border p-0.5" role="group" aria-label="Spatial grain">
			{#each workspace.grainOptions as opt (opt.grain)}
				<button
					type="button"
					aria-pressed={workspace.selectedItem?.result_grain === opt.grain}
					class={`flex-1 rounded px-2 py-1 text-xs ${
						workspace.selectedItem?.result_grain === opt.grain
							? 'bg-accent text-accent-foreground'
							: 'text-muted-foreground hover:text-foreground'
					}`}
					onclick={() => workspace.selectGrain(opt.grain)}
				>
					{GRAIN_LABELS[opt.grain] ?? opt.grain}
				</button>
			{/each}
		</div>
	{/if}

	<div class="flex items-start justify-between gap-2">
		<div>
			<h2 data-testid="metric-readout-title" class="text-sm font-semibold">
				{workspace.metricLabel}
			</h2>
			<p class="text-muted-foreground text-xs">{workspace.metricCaption}</p>
		</div>
	</div>

	{#if workspace.isRegion}
		<!-- Region grain: a single whole-city value as a KPI (no choropleth/chart). -->
		{#if workspace.regionLoading}
			<div
				role="status"
				aria-live="polite"
				class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
			>
				<div class="flex items-center gap-2">
					<Spinner class="text-primary size-4" aria-hidden="true" />
					<p class="text-sm font-medium">Loading the city value…</p>
				</div>
				<Skeleton class="mt-4 h-9 w-24" />
			</div>
		{:else}
			<div
				data-testid="region-kpi"
				class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
			>
				<p class="text-3xl font-semibold tabular-nums">{formatKpi(workspace.regionValue)}</p>
				<p class="text-muted-foreground mt-1 text-xs">{workspace.metricCaption}</p>
			</div>
		{/if}
		{#if workspace.selection.selectedResultSetId && !workspace.regionLoading}
			<ExportMenu
				projectId={workspace.projectId}
				resultSetId={workspace.selection.selectedResultSetId}
			/>
		{/if}
	{:else}
		{#if workspace.metricLoading}
			<div
				role="status"
				aria-live="polite"
				class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
			>
				<div class="flex items-center gap-2">
					<Spinner class="text-primary size-4" aria-hidden="true" />
					<div>
						<p class="text-sm font-medium">Loading</p>
						<p class="text-muted-foreground text-xs">
							Preparing the map, summary and distribution.
						</p>
					</div>
				</div>
				<div class="mt-4 space-y-2">
					<Skeleton class="h-7 w-28" />
					<div class="grid grid-cols-4 gap-2">
						<Skeleton class="h-10" />
						<Skeleton class="h-10" />
						<Skeleton class="h-10" />
						<Skeleton class="h-10" />
					</div>
				</div>
			</div>
			<section class="space-y-1.5">
				<div class="flex items-center justify-between">
					<h3 class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
						Distribution
					</h3>
				</div>
				<div class="rounded-lg border p-3">
					<div class="flex h-32 items-end gap-1">
						<Skeleton class="h-16 flex-1 rounded-sm" />
						<Skeleton class="h-24 flex-1 rounded-sm" />
						<Skeleton class="h-20 flex-1 rounded-sm" />
						<Skeleton class="h-12 flex-1 rounded-sm" />
						<Skeleton class="h-8 flex-1 rounded-sm" />
						<Skeleton class="h-5 flex-1 rounded-sm" />
					</div>
				</div>
			</section>
		{:else}
			<BenchmarkCard
				label={workspace.metricLabel}
				caption={workspace.metricCaption}
				unit={workspace.metricUnit}
				values={workspace.values}
			/>
		{/if}

		{#if workspace.selectedItem && workspace.selection.selectedResultSetId && !workspace.metricLoading}
			<ExportMenu
				projectId={workspace.projectId}
				resultSetId={workspace.selection.selectedResultSetId}
			/>
		{/if}

		{#if !workspace.metricLoading}
			<!-- The chart stays visible — it is the map's brush filter, not decoration
			 — but its four controls (bars/violin, lin/log, bin count) were a row of
			 chrome above a small chart, permanently. They move behind a disclosure;
			 the defaults are what almost every reading uses. -->
			<section class="space-y-1.5">
				<div class="flex items-center justify-between gap-2">
					<h3 class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
						Distribution
					</h3>
					<details class="group relative">
						<summary
							class="text-muted-foreground hover:text-foreground cursor-pointer list-none text-[11px] select-none"
							aria-label="Distribution options"
						>
							Options
						</summary>
						<div
							class="bg-popover absolute right-0 z-20 mt-1 flex items-center gap-1 rounded-md border p-1 shadow-md"
						>
							<div class="flex gap-0.5 rounded-md border p-0.5">
								{#each CHART_KINDS as opt (opt.k)}
									<button
										type="button"
										aria-pressed={chartKind === opt.k}
										class={`rounded px-1.5 py-0.5 text-[10px] ${
											chartKind === opt.k
												? 'bg-accent text-accent-foreground'
												: 'text-muted-foreground hover:text-foreground'
										}`}
										onclick={() => workspace.selection.setChartKind(opt.k)}
									>
										{opt.label}
									</button>
								{/each}
							</div>
							<div class="flex gap-0.5 rounded-md border p-0.5">
								{#each AXIS_SCALES as opt (opt.k)}
									<button
										type="button"
										aria-pressed={axisScale === opt.k}
										class={`rounded px-1.5 py-0.5 text-[10px] ${
											axisScale === opt.k
												? 'bg-accent text-accent-foreground'
												: 'text-muted-foreground hover:text-foreground'
										}`}
										onclick={() => workspace.selection.setAxisScale(opt.k)}
									>
										{opt.label}
									</button>
								{/each}
							</div>
							<input
								type="number"
								min="8"
								max="80"
								step="1"
								size="1"
								value={binCount}
								aria-label="Distribution classes"
								class="border-input bg-input/30 h-6 w-12 min-w-0 rounded border px-1 text-right text-[10px] tabular-nums"
								onchange={(e) =>
									workspace.selection.setBinCount(
										Number((e.currentTarget as HTMLInputElement).value)
									)}
							/>
						</div>
					</details>
				</div>
				<DistributionChart
					values={workspace.values}
					scale={workspace.scale}
					selection={workspace.selection}
					kind={chartKind}
					bins={binCount}
					{axisScale}
				/>
			</section>
		{/if}
	{/if}
</div>
