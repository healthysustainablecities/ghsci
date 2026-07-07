<script lang="ts">
	// TEMPORARY comparison view — all region-grain (city-level) indicator values in
	// one table, side-by-side with hardcoded legacy reference numbers + a Δ% column,
	// to validate the v2 rebuild against the legacy output. Remove before release:
	// delete this route folder + the one `navSections` entry in $lib/nav/sections.ts.
	import { goto } from '$app/navigation';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { projectStore } from '$lib/stores/project.svelte';
	import RegionRow from './RegionRow.svelte';

	const projectId = () => projectStore.id;
	const listing = projectIndicatorsQuery(projectId);

	// All region-grain numeric indicators = the legacy city-level columns; one
	// value per indicator. Sorted by slug for a stable, scan-friendly order.
	const regionItems = $derived(
		(listing.data?.items ?? [])
			.filter((it) => it.result_grain === 'region' && it.value_type === 'numeric')
			.sort((a, b) => a.slug.localeCompare(b.slug))
	);

	let threshold = $state(1);
</script>

<svelte:head><title>GHSCI — Region check</title></svelte:head>

<div class="h-full overflow-y-auto p-6">
	<div
		class="mb-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
	>
		Temporary comparison view — region-level indicator values vs legacy. Remove before release.
	</div>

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
			No region-grain indicators found. Compute indicators on the
			<a class="text-primary underline" href="/indicators">Indicators</a> page first.
		</p>
	{:else}
		<div class="mb-3 flex items-center gap-4 text-xs">
			<span class="text-muted-foreground"
				>Legacy = Las Palmas reference (data_parity parity report)</span
			>
			<label for="thresh" class="ml-auto">Flag if |Δ%| &gt;</label>
			<input
				id="thresh"
				type="number"
				min="0"
				step="0.5"
				bind:value={threshold}
				class="border-input bg-input/30 h-7 w-16 rounded border px-1 text-right tabular-nums"
			/>
		</div>

		<div class="overflow-x-auto rounded-lg border">
			<table class="w-full text-sm">
				<thead class="bg-muted/50 text-muted-foreground text-left text-xs">
					<tr>
						<th class="px-3 py-2 font-medium">slug</th>
						<th class="px-3 py-2 font-medium">name</th>
						<th class="px-3 py-2 text-right font-medium">ours</th>
						<th class="px-3 py-2 text-right font-medium">unit</th>
						<th class="px-3 py-2 text-right font-medium">legacy</th>
						<th class="px-3 py-2 text-right font-medium">Δ%</th>
						<th class="px-2 py-2"></th>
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
