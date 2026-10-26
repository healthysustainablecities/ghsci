<script lang="ts">
	// The data table's sheet: the rows read off the map when it opened (modal, so
	// the map cannot move under it), sorted from the column headers, highest value
	// first. Loaded on the first open, so the dialog stays out of the legend's
	// download.
	import { ArrowDown, ArrowUp } from '@lucide/svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';
	import { sortRows, type SortDirection, type SortKey, type ViewSnapshot } from './viewRows';

	let {
		view,
		unit = '',
		onClose
	}: {
		/** The features on screen when it opened, and whether they are overview areas. */
		view: ViewSnapshot;
		/** The values' unit, said once above the table. */
		unit?: string;
		onClose: () => void;
	} = $props();

	// A table this long is already more than anyone reads row by row; the sort
	// decides which rows these are.
	const LIMIT = 500;

	let sortKey = $state<SortKey>('value');
	let direction = $state<SortDirection>('descending');
	const shown = $derived(sortRows(view.rows, sortKey, direction).slice(0, LIMIT));
	const people = $derived(view.rows.some((row) => row.population !== null));
	const title = $derived(view.areas ? m.map_data_title_areas() : m.map_data_title_cells());

	function sortBy(key: SortKey) {
		if (key === sortKey) direction = direction === 'descending' ? 'ascending' : 'descending';
		else [sortKey, direction] = [key, 'descending'];
	}

	const coordinate = (n: number) =>
		formatNumber(n, { minimumFractionDigits: 4, maximumFractionDigits: 4 });
	const control =
		'hover:bg-accent hover:text-accent-foreground focus-visible:ring-ring -mx-1 inline-flex items-center gap-1 rounded px-1 font-medium outline-none focus-visible:ring-2';
</script>

{#snippet sortable(key: SortKey, label: string)}
	<th
		scope="col"
		class="bg-card sticky top-0 px-2 py-1.5 text-right"
		aria-sort={key === sortKey ? direction : undefined}
	>
		<button type="button" class={control} onclick={() => sortBy(key)}>
			{label}
			{#if key === sortKey}
				{#if direction === 'descending'}
					<ArrowDown class="size-3" aria-hidden="true" />
				{:else}
					<ArrowUp class="size-3" aria-hidden="true" />
				{/if}
			{/if}
		</button>
	</th>
{/snippet}

<Sheet.Root open onOpenChange={(open) => !open && onClose()}>
	<Sheet.Content>
		<div class="mx-auto max-w-2xl space-y-2">
			<Sheet.Title class="text-base font-semibold">{title}</Sheet.Title>
			<Sheet.Description class="text-muted-foreground text-sm">
				{#if !view.rows.length}
					{m.map_data_empty()}
				{:else}
					{view.areas
						? m.map_data_areas({ count: formatNumber(view.rows.length) })
						: m.map_data_cells({ count: formatNumber(view.rows.length) })}
					{#if unit}{m.map_data_unit({ unit })}{/if}
					{#if view.rows.length > LIMIT}{m.map_data_capped({
							shown: formatNumber(LIMIT)
						})}{/if}
				{/if}
			</Sheet.Description>
			{#if view.rows.length}
				<table class="w-full text-sm tabular-nums" aria-label={title}>
					<thead class="text-muted-foreground text-xs">
						<tr>
							{@render sortable('value', m.legend_column_value())}
							{#if people}
								{@render sortable('population', m.legend_column_people())}
							{/if}
							<th scope="col" class="bg-card sticky top-0 px-2 py-1.5 text-right font-medium">
								{m.map_data_column_location()}
							</th>
						</tr>
					</thead>
					<tbody>
						{#each shown as row (row.id)}
							<tr class="border-t">
								<td class="px-2 py-1 text-right">{formatHeadline(row.value, unit)}</td>
								{#if people}
									<td class="px-2 py-1 text-right">
										{row.population === null ? '' : formatNumber(Math.round(row.population))}
									</td>
								{/if}
								<td class="text-muted-foreground px-2 py-1 text-right">
									{m.map_data_location({
										lat: coordinate(row.centre[1]),
										lng: coordinate(row.centre[0])
									})}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			{/if}
			<div class="flex justify-end pt-1">
				<Sheet.Close class={buttonVariants({ variant: 'outline', size: 'sm' })}>
					{m.card_close()}
				</Sheet.Close>
			</div>
		</div>
	</Sheet.Content>
</Sheet.Root>
