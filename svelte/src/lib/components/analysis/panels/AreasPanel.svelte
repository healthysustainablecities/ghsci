<script lang="ts">
	// Panel: the user's own areas. Pick a measure and the map colours each area by
	// it; the list says the same in numbers, with the people behind each and the
	// whole city on top to read them against. The CSV has every figure.
	import { Download } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import type { AreaSummary } from '#lib/api/areaSummary.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';
	import * as msg from '#lib/paraglide/messages.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	const NONE = '';
	const measure = $derived(workspace.areaMeasure);
	const options = $derived([
		{ value: NONE, label: msg.areas_measure_none() },
		...workspace.areaMeasures.map((item) => ({ value: item.slug, label: item.label }))
	]);
	const figure = (value: number | null) =>
		value === null ? '—' : formatHeadline(value, measure?.unitLabel);
	const people = (value: number | null) => (value === null ? '—' : formatHeadline(value, 'people'));
	// The areas' residents against the city's, said as the report says it.
	const addUp = $derived(workspace.areasAddUp);
	// One `areas_dont_add_up_${shortfall}` message per reason, as the report's
	// `about_areas_${shortfall}`. Named, not looked up by a built key: a computed key
	// on the messages namespace would keep every message in the bundle.
	const notes: Record<
		NonNullable<AreaSummary['shortfall']>,
		typeof msg.areas_dont_add_up_partial
	> = {
		overlap: msg.areas_dont_add_up_overlap,
		edge_slivers: msg.areas_dont_add_up_edge_slivers,
		border_cells_whole: msg.areas_dont_add_up_border_cells_whole,
		partial: msg.areas_dont_add_up_partial
	};
	const addUpNote = $derived.by(() => {
		if (!addUp?.shortfall) return null;
		return notes[addUp.shortfall]({
			count: workspace.areaRows.length,
			areas: people(addUp.areas),
			city: people(addUp.city)
		});
	});
	const percent = (share: number) =>
		formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });

	function download(): void {
		const file = new Blob([workspace.areaCsv()], { type: 'text/csv' });
		const link = document.createElement('a');
		link.href = URL.createObjectURL(file);
		link.download = 'custom-areas.csv';
		link.click();
		URL.revokeObjectURL(link.href);
	}
</script>

<div class="min-w-0 space-y-3" data-testid="areas-panel">
	<SelectField
		label={msg.areas_measure()}
		value={measure?.slug ?? NONE}
		onvalue={(slug: string) => workspace.selectAreaMeasure(slug || null)}
		{options}
		description={msg.areas_reading()}
	/>

	{#if addUpNote}
		<p class="text-muted-foreground text-xs" data-testid="areas-add-up">{addUpNote}</p>
	{/if}

	{#if measure && workspace.areasOverlap}
		<p class="text-muted-foreground text-xs" data-testid="areas-overlap">
			{msg.areas_overlap_note()}
		</p>
	{/if}

	<table
		class="w-full text-xs tabular-nums"
		aria-label={msg.areas_list_label({ measure: measure?.label ?? msg.areas_column_area() })}
	>
		<thead class="text-muted-foreground text-[11px]">
			<tr>
				<th scope="col" class="pb-1 text-left font-medium">{msg.areas_column_area()}</th>
				{#if measure}
					<th scope="col" class="pb-1 pl-2 text-right font-medium">{measure.unitLabel}</th>
				{/if}
				<th scope="col" class="pb-1 pl-2 text-right font-medium">{msg.legend_column_people()}</th>
			</tr>
		</thead>
		<tbody>
			{#if measure?.cityValue != null}
				<tr class="border-b font-semibold" data-testid="areas-city">
					<th scope="row" class="py-1 text-left font-semibold">{msg.areas_whole_city()}</th>
					<td class="py-1 pl-2 text-right">{figure(measure.cityValue)}</td>
					<td></td>
				</tr>
			{/if}
			{#each workspace.areaRows as row (row.id)}
				<tr>
					<th scope="row" class="py-1 text-left font-normal">
						{row.name}
						{#if row.analysedShare < 0.995}
							<span class="text-muted-foreground block text-[11px]">
								{msg.areas_partly_inside({ share: percent(row.analysedShare) })}
							</span>
						{/if}
					</th>
					{#if measure}
						<td class="py-1 pl-2 text-right">{figure(row.value)}</td>
					{/if}
					<td class="py-1 pl-2 text-right">{people(row.people)}</td>
				</tr>
			{/each}
		</tbody>
	</table>

	<Button variant="outline" size="sm" onclick={download}>
		<Download class="size-4" aria-hidden="true" />
		{msg.areas_download_csv()}
	</Button>
</div>
