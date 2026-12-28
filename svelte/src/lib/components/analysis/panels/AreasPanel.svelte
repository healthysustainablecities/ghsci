<script lang="ts">
	// Panel: the user's own areas. Pick a measure and the map colours each area by
	// it; the list says the same in numbers, with the people behind each and the
	// whole city on top to read them against, or as walking distances, which have no
	// figure for the city. The CSV has every published figure.
	import { Download } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import type { AreasController } from '#lib/analysis/areasController.svelte.js';
	import type { AreaSummary } from '#lib/api/areaSummary.js';
	import type { AreaRow } from '#lib/components/analysis/areaModel.js';
	import { exactDistance, walkingText } from '#lib/choropleth/index.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';
	import * as msg from '#lib/paraglide/messages.js';

	let { areas }: { areas: AreasController } = $props();

	const NONE = '';
	const measure = $derived(areas.measure);
	const options = $derived([
		{ value: NONE, label: msg.areas_measure_none() },
		...areas.measures.map((item) => ({ value: item.slug, label: item.label }))
	]);
	const figure = (value: number | null) =>
		value === null ? '—' : formatHeadline(value, measure?.unitLabel);
	const reading = ({ value, beyond }: AreaRow) => {
		if (areas.horizon === null || (value === null && !beyond)) return figure(value);
		return value === null
			? msg.access_more_than({ distance: exactDistance(areas.horizon) })
			: walkingText(value);
	};
	const people = (value: number | null) => (value === null ? '—' : formatHeadline(value, 'people'));
	// The areas' residents against the city's, said as the report says it.
	const addUp = $derived(areas.addUp);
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
			count: areas.rows.length,
			areas: people(addUp.areas),
			city: people(addUp.city)
		});
	});
	const percent = (share: number) =>
		formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });

	function download(): void {
		const file = new Blob([areas.csv()], { type: 'text/csv' });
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
		onvalue={(slug: string) => areas.select(slug || null)}
		{options}
		description={areas.horizon === null ? msg.areas_reading() : undefined}
	/>

	{#if addUpNote}
		<p class="text-muted-foreground text-xs" data-testid="areas-add-up">{addUpNote}</p>
	{/if}

	{#if measure && areas.overlap}
		<p class="text-muted-foreground text-xs" data-testid="areas-overlap">
			{msg.areas_overlap_note()}
		</p>
	{/if}

	<table
		class="w-full text-xs tabular-nums"
		aria-label={msg.areas_list_label({ measure: measure?.label ?? msg.areas_column_area() })}
	>
		<thead class="text-muted-foreground text-2xs">
			<tr>
				<th scope="col" class="pb-1 text-left font-medium">{msg.areas_column_area()}</th>
				{#if measure}
					<th scope="col" class="pb-1 pl-2 text-right font-medium">
						{areas.horizon === null ? measure.unitLabel : msg.access_walking_distance()}
					</th>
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
			{#each areas.rows as row (row.id)}
				<tr>
					<th scope="row" class="py-1 text-left font-normal">
						{row.name}
						{#if row.analysedShare < 0.995}
							<span class="text-muted-foreground block text-2xs">
								{msg.areas_partly_inside({ share: percent(row.analysedShare) })}
							</span>
						{/if}
					</th>
					{#if measure}
						<td class="py-1 pl-2 text-right">{reading(row)}</td>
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
