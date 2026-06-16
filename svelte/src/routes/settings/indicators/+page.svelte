<script lang="ts">
	// Indicators settings: per-indicator parameter overrides + variant selection,
	// written to the autosaving draft (config.indicators = { overrides, disabled }).
	// Organised like /indicators — collapsible family cards, modern↔legacy pairs
	// merged into one row, each row expanding to its parameter form on demand.
	import { SvelteSet } from 'svelte/reactivity';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import { Switch } from '$lib/components/ui/switch';
	import IndicatorConfigSection from '$lib/components/indicators/IndicatorConfigSection.svelte';
	import { buildLogicalIndicators, groupByFamily } from '$lib/components/indicators/logical';
	import { hasParams } from '$lib/components/indicators/indicatorParams';

	const listing = projectIndicatorsQuery(() => projectStore.id ?? '');

	let compareLegacy = $state(false);
	const collapsed = new SvelteSet<string>();

	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}

	// Only indicators you can actually change: those with parameters or a legacy
	// variant. Then merge pairs and group by family (reused from /indicators).
	const configurable = $derived(
		(listing.data?.items ?? []).filter((it) => hasParams(it) || it.variant_slug)
	);
	const groups = $derived(groupByFamily(buildLogicalIndicators(configurable)));
</script>

<svelte:head>
	<title>Indicators — Settings — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Indicators"
	description="Tune each indicator's parameters and pick which variants to compute. Indicators run on their modern defaults unless you override them here; expand a row to edit. Values are validated against each indicator's schema when you run indicators."
>
	{#if !projectStore.id}
		<p class="text-muted-foreground text-sm">Save the project first to configure indicators.</p>
	{:else if listing.isLoading}
		<p class="text-muted-foreground text-sm">Loading indicator catalog…</p>
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			Could not load the indicator catalog. Run an ingest first, then retry.
		</p>
	{:else if groups.length === 0}
		<p class="text-muted-foreground text-sm">No configurable indicators in the catalog.</p>
	{:else}
		<div class="flex items-center justify-end">
			<label class="flex items-center gap-2 text-sm">
				<span class="text-muted-foreground">Configure legacy variants</span>
				<Switch checked={compareLegacy} onCheckedChange={(v) => (compareLegacy = v)} />
			</label>
		</div>

		<div class="flex flex-col gap-4">
			{#each groups as g (g.key)}
				<IndicatorConfigSection
					group={g}
					collapsed={collapsed.has(g.key)}
					{compareLegacy}
					onToggle={() => toggle(g.key)}
				/>
			{/each}
		</div>
	{/if}
</ConfigSection>
