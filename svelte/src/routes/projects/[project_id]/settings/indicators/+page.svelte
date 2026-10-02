<script lang="ts">
	// Indicators settings: per-indicator parameter overrides, written to the
	// autosaving draft (config.indicators = { overrides, disabled }). Organised
	// like /indicators — collapsible family cards, each row expanding to its
	// parameter form on demand.
	import { SvelteSet } from 'svelte/reactivity';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import IndicatorConfigSection from '#lib/components/indicators/IndicatorConfigSection.svelte';
	import { groupByFamily } from '#lib/components/indicators/logical.js';
	import { hasParams } from '#lib/components/indicators/indicatorParams.js';
	import * as m from '#lib/paraglide/messages.js';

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

	// Project-level access-score method (config.access_scores.scoring): one
	// decision for the sample-point AND grid access families, seeded on the
	// backend under the per-slug overrides rendered below (which still win).
	// '' encodes null/absent ("published default") — <select> values are strings.
	const accessScoring = $derived(projectStore.config.access_scores?.scoring ?? '');

	function setAccessScoring(value: string) {
		if (value === '') {
			// Back to "no preference": drop the section rather than storing null.
			delete projectStore.config.access_scores;
			return;
		}
		projectStore.config.access_scores = {
			...projectStore.config.access_scores,
			scoring: value as 'binary' | 'soft_threshold'
		};
	}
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
		<div class="mb-4 flex flex-col gap-1">
			<label class="text-sm font-medium" for="access-scoring">{m.access_scoring_label()}</label>
			<select
				id="access-scoring"
				class="border-input bg-background w-fit rounded-md border px-2 py-1 text-sm"
				value={accessScoring}
				onchange={(e) => setAccessScoring(e.currentTarget.value)}
			>
				<option value="">{m.access_scoring_default()}</option>
				<option value="binary">{m.access_scoring_binary()}</option>
				<option value="soft_threshold">{m.access_scoring_soft()}</option>
			</select>
			<p class="text-muted-foreground text-xs">{m.access_scoring_help()}</p>
		</div>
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
