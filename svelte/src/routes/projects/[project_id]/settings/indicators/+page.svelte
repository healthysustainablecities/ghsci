<script lang="ts">
	// Indicators settings: per-indicator parameter overrides, written to the
	// autosaving draft (config.indicators = { overrides, disabled }). Organised
	// like /indicators — collapsible family cards, each row expanding to its
	// parameter form on demand.
	import { SvelteSet } from 'svelte/reactivity';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import IndicatorConfigSection from '$lib/components/indicators/IndicatorConfigSection.svelte';
	import { groupByFamily } from '$lib/components/indicators/logical';
	import { hasParams } from '$lib/components/indicators/indicatorParams';

	const listing = projectIndicatorsQuery(() => projectStore.id ?? '');

	const collapsed = new SvelteSet<string>();

	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}

	// Only indicators you can actually change: those with parameters. Then group
	// by family (reused from /indicators).
	const configurable = $derived((listing.data?.items ?? []).filter((it) => hasParams(it)));
	const groups = $derived(groupByFamily(configurable));
</script>

<svelte:head>
	<title>Indicators — Settings — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Indicators"
	description="Tune each indicator's parameters. Indicators run on their published defaults unless you override them here; expand a row to edit. Values are validated against each indicator's schema when you run indicators."
>
	{#if !projectStore.id}
		<p class="text-muted-foreground text-sm">Save the project first to configure indicators.</p>
	{:else if listing.isLoading}
		<LoadingState size="inline" message="Loading indicator catalog…" />
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			Could not load the indicator catalog. Run an ingest first, then retry.
		</p>
	{:else if groups.length === 0}
		<p class="text-muted-foreground text-sm">No configurable indicators in the catalog.</p>
	{:else}
		<div class="flex flex-col gap-4">
			{#each groups as g (g.key)}
				<IndicatorConfigSection
					group={g}
					collapsed={collapsed.has(g.key)}
					onToggle={() => toggle(g.key)}
				/>
			{/each}
		</div>
	{/if}
</ConfigSection>
