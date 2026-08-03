<script lang="ts">
	// TEMPORARY validation view — every region-grain (city-level) indicator value
	// side-by-side with the legacy Las Palmas gpkg reference + a Δ% column, to check the
	// v2 rebuild. It is intentionally reachable only by direct URL and is not
	// exposed in the application navigation. Remove this route folder before release.
	import { goto } from '$app/navigation';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { projectStore } from '$lib/stores/project.svelte';
	import RegionRow from './RegionRow.svelte';

	const projectId = () => projectStore.id;
	const listing = projectIndicatorsQuery(projectId);

	// All region-grain numeric indicators = the legacy city-level columns; one value per
	// indicator. Sorted by slug for a stable, scan-friendly order.
	const regionItems = $derived(
		(listing.data?.items ?? [])
			.filter((it) => it.result_grain === 'region' && it.value_type === 'numeric')
			.sort((a, b) => a.slug.localeCompare(b.slug))
	);
	// `ours` is only available once an indicator has been computed (has a result set).
	const computedCount = $derived(regionItems.filter((it) => it.result_set_id != null).length);

	let threshold = $state(1);
</script>

<svelte:head><title>GHSCI — Parity</title></svelte:head>

<div class="h-full overflow-y-auto">
	<div class="mx-auto max-w-6xl p-6">
		<header class="mb-5">
			<h1 class="text-xl font-semibold">Parity check</h1>
			<p class="text-muted-foreground mt-1 text-sm">
				v2 region (city-level) values vs the legacy Las Palmas reference (5000 m gpkg). Δ% = (ours -
				legacy) / legacy.
			</p>
		</header>

		{#if !projectStore.id}
			<div class="text-muted-foreground flex flex-col items-start gap-2 text-sm">
				<p>Open a project first.</p>
				<button class="text-primary underline" onclick={() => goto('/')}>Choose a project</button>
			</div>
		{:else if listing.isPending}
			<p class="text-muted-foreground text-sm">Loading indicators…</p>
		{:else if listing.isError}
			<p class="text-destructive text-sm">Could not load indicators. Is the backend running?</p>
		{:else if regionItems.length === 0}
			<p class="text-muted-foreground text-sm">
				No region-grain indicators found. Run the analysis on the
				<a class="text-primary underline" href="/indicators">Indicators</a> page first.
			</p>
		{:else}
			<div class="mb-3 flex flex-wrap items-center gap-2 text-xs">
				<span class="border-border rounded-full border px-2.5 py-1 tabular-nums"
					>{regionItems.length} region indicators</span
				>
				<span
					class="rounded-full border px-2.5 py-1 tabular-nums {computedCount > 0
						? 'border-emerald-300 text-emerald-700 dark:border-emerald-800 dark:text-emerald-300'
						: 'border-amber-300 text-amber-700 dark:border-amber-800 dark:text-amber-300'}"
					>{computedCount} / {regionItems.length} computed</span
				>
				<label for="thresh" class="ml-auto flex items-center gap-2">Flag if |Δ%| &gt;</label>
				<input
					id="thresh"
					type="number"
					min="0"
					step="0.5"
					bind:value={threshold}
					class="border-input bg-input/30 h-7 w-16 rounded border px-1 text-right tabular-nums"
				/>
			</div>

			{#if computedCount === 0}
				<div
					class="mb-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2.5 text-sm text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
				>
					<p class="font-medium">No computed results for this project yet.</p>
					<p class="mt-0.5 text-xs">
						The <span class="font-mono">ours</span> column stays empty until the analysis runs. Open
						the
						<a class="font-medium underline" href="/indicators">Indicators</a> page and run Compute, then
						return here to compare against legacy.
					</p>
				</div>
			{/if}

			<div class="overflow-x-auto rounded-lg border">
				<table class="w-full text-sm">
					<thead class="bg-muted/50 text-muted-foreground sticky top-0 text-left text-xs">
						<tr>
							<th class="px-3 py-2 font-medium">slug</th>
							<th class="px-3 py-2 font-medium">name</th>
							<th class="px-3 py-2 text-right font-medium">ours</th>
							<th class="px-3 py-2 text-right font-medium">unit</th>
							<th class="px-3 py-2 text-right font-medium">legacy</th>
							<th class="py-2 pr-4 pl-3 text-right font-medium">Δ%</th>
						</tr>
					</thead>
					<tbody class="divide-y">
						{#each regionItems as item (item.slug)}
							<RegionRow projectId={projectStore.id} {item} {threshold} />
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	</div>
</div>
