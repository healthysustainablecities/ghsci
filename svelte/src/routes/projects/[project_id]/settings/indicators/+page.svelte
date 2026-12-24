<script lang="ts">
	// Indicators settings: which published metrics the project shows and computes,
	// then per-indicator parameter overrides, written to the autosaving draft
	// (config.indicators = { overrides, display }). Organised
	// like /indicators — collapsible family cards, each row expanding to its
	// parameter form on demand.
	import { SvelteSet } from 'svelte/reactivity';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { catalogEnumsQuery } from '#lib/api/queries.js';
	import type { Topic } from '#lib/components/indicators/families.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import IndicatorConfigSection from '#lib/components/indicators/IndicatorConfigSection.svelte';
	import MetricDisplayList from '#lib/components/indicators/MetricDisplayList.svelte';
	import { groupByFamily } from '#lib/components/indicators/logical.js';
	import { hasParams } from '#lib/components/indicators/indicatorParams.js';
	import * as m from '#lib/paraglide/messages.js';

	const listing = projectIndicatorsQuery(() => projectStore.id ?? '');
	const listingFailure = lastFailure(listing);
	const enums = catalogEnumsQuery();
	const topics = $derived((enums.data as { topics?: Topic[] } | undefined)?.topics ?? []);

	const collapsed = new SvelteSet<string>();

	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}

	// Only indicators you can actually change: those with parameters, grouped by topic.
	const configurable = $derived((listing.data?.items ?? []).filter((it) => hasParams(it)));
	const groups = $derived(groupByFamily(configurable, topics));

	// Project-level access-score method (config.access_scores.scoring): one
	// decision for the sample-point AND grid access families, seeded on the
	// backend under the per-slug overrides rendered below (which still win).
	// '' encodes null/absent ("published default") — <select> values are strings.
	const accessScoring = $derived(projectStore.config.access_scores?.scoring ?? '');

	function setAccessScoring(value: string) {
		const next = { ...projectStore.config.access_scores };
		// Back to "no preference": drop the key rather than storing null.
		if (value === '') delete next.scoring;
		else next.scoring = value as 'binary' | 'soft_threshold';
		setAccessScores(next);
	}

	// The project search limit (config.access_scores.search_limit_m): how far every
	// access distance is searched. Absent = the backend default (2000 m).
	const SEARCH_LIMIT_DEFAULT = 2000;
	const searchLimit = $derived(
		projectStore.config.access_scores?.search_limit_m ?? SEARCH_LIMIT_DEFAULT
	);

	function setSearchLimit(value: number) {
		const next = { ...projectStore.config.access_scores };
		// Rounded to the 100 m step (the backend field is an int) and clamped to its
		// 500-3000 m, so a typed value never fails the run.
		if (Number.isFinite(value))
			next.search_limit_m = Math.min(3000, Math.max(500, Math.round(value / 100) * 100));
		else delete next.search_limit_m;
		setAccessScores(next);
	}

	function setAccessScores(next: NonNullable<typeof projectStore.config.access_scores>) {
		if (Object.keys(next).length === 0) delete projectStore.config.access_scores;
		else projectStore.config.access_scores = next;
	}
</script>

<svelte:head>
	<title>{m.indicators_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_indicators()} description={m.indicators_description()}>
	{#if !projectStore.id}
		<p class="text-muted-foreground text-sm">{m.indicators_save_first()}</p>
	{:else}
		<MetricDisplayList />
		{#if (listing.isLoading && !listingFailure.current) || enums.isLoading}
			<LoadingState size="inline" message={m.indicators_loading()} />
		{:else if listingFailure.current}
			<p class="text-destructive text-sm">
				{m.indicators_load_failed()}
			</p>
		{:else if groups.length === 0}
			<p class="text-muted-foreground text-sm">{m.indicators_none()}</p>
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
			<div class="mb-4 flex flex-col gap-1">
				<label class="text-sm font-medium" for="access-search-limit">
					{m.access_search_limit_label()}
				</label>
				<input
					id="access-search-limit"
					type="number"
					min="500"
					max="3000"
					step="100"
					class="border-input bg-background w-28 rounded-md border px-2 py-1 text-sm"
					value={searchLimit}
					onchange={(e) => {
						setSearchLimit(e.currentTarget.valueAsNumber);
						// The typed text is replaced by what was saved, also when that is unchanged.
						e.currentTarget.value = String(searchLimit);
					}}
				/>
				<p class="text-muted-foreground text-xs">{m.access_search_limit_help()}</p>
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
	{/if}
</ConfigSection>
