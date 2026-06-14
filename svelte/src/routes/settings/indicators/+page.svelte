<script lang="ts">
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import IndicatorsEditor from '$lib/components/indicators/IndicatorsEditor.svelte';

	const listing = projectIndicatorsQuery(() => projectStore.id ?? '');
</script>

<svelte:head>
	<title>Indicators — Settings — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Indicators"
	description="Per-indicator method and parameter overrides. Each indicator runs on its modern defaults unless you override a parameter here; toggle Compute to pick a legacy vs modern variant. Validated against each indicator's schema when you run indicators."
>
	{#if !projectStore.id}
		<p class="text-muted-foreground text-sm">Save the project first to configure indicators.</p>
	{:else if listing.isLoading}
		<p class="text-muted-foreground text-sm">Loading indicator catalog…</p>
	{:else if listing.isError}
		<p class="text-destructive text-sm">
			Could not load the indicator catalog. Run an ingest first, then retry.
		</p>
	{:else}
		<IndicatorsEditor items={listing.data?.items ?? []} />
	{/if}
</ConfigSection>
