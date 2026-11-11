<script lang="ts">
	// Settings › Aggregation: what the results are reported by (the grid, or the
	// user's own areas), then the grid every figure is measured on either way.
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import AggregationEditor from '#lib/components/aggregation/AggregationEditor.svelte';
	import CustomAreasEditor from '#lib/components/aggregation/CustomAreasEditor.svelte';
	import ChoiceGroup, { type Choice } from '#lib/components/settings/ChoiceGroup.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { untrack } from 'svelte';

	type ResultsBy = 'grid' | 'areas';
	const uid = $props.id();
	const saved = $derived(projectStore.config.custom_areas);

	// With a file the draft says (`report_by_areas`, absent is the grid). Without one
	// `custom_areas` cannot exist, so Custom areas chosen before any upload lives
	// here until the upload saves it. Seeded from the draft, so removing the file
	// leaves the choice where it was.
	let chosen = $state<ResultsBy>(
		untrack(() => (projectStore.config.custom_areas?.report_by_areas ? 'areas' : 'grid'))
	);
	const resultsBy = $derived<ResultsBy>(
		saved ? (saved.report_by_areas ? 'areas' : 'grid') : chosen
	);

	// Grid keeps the file and its settings: removing it is the editor's own button.
	function choose(value: ResultsBy): void {
		chosen = value;
		if (saved) saved.report_by_areas = value === 'areas';
	}

	const CHOICES = $derived<Choice<ResultsBy>[]>([
		{
			value: 'grid',
			label: m.aggregation_grid(),
			description: m.aggregation_results_grid_description()
		},
		{
			value: 'areas',
			label: m.settings_section_custom_areas(),
			description: m.custom_areas_description()
		}
	]);
</script>

<svelte:head>
	<title>{m.aggregation_page_title()}</title>
</svelte:head>

<ConfigSection
	title={m.settings_section_aggregation()}
	description={m.aggregation_description()}
	hint={m.hint_aggregation()}
>
	<div class="space-y-8">
		<div class="space-y-3">
			<div class="space-y-1">
				<p id="{uid}-by" class="text-sm font-semibold tracking-wide">
					{m.aggregation_results_by()}
				</p>
				<p id="{uid}-by-hint" class="text-muted-foreground text-sm">
					{m.aggregation_results_by_hint()}
				</p>
			</div>
			<ChoiceGroup
				value={resultsBy}
				onValueChange={choose}
				choices={CHOICES}
				labelledby="{uid}-by"
				describedby="{uid}-by-hint"
			/>
		</div>
		{#if resultsBy === 'areas' || saved}
			<CustomAreasEditor reportByAreas={resultsBy === 'areas'} />
		{/if}
		<AggregationEditor />
	</div>
</ConfigSection>
