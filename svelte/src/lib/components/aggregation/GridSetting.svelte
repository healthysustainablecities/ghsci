<script lang="ts">
	import {
		catalogGridsQuery,
		regionGridEstimateQuery,
		type RegionInput
	} from '#lib/api/queries.js';
	import Setting from '#lib/components/settings/Setting.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { gridEstimateInput, gridLattices } from '#lib/region/gridEstimate.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import {
		applyGrid,
		canonicalGrid,
		DEFAULT_CANONICAL_GRID
	} from '#lib/stores/project/defaults.js';
	import { formatNumber } from '#lib/utils.js';

	// The grid every figure is measured on. Its choice carries the method and the points
	// that go with it (`applyGrid`).
	const grids = catalogGridsQuery();
	const lattices = $derived(gridLattices(grids.data));
	const grid = $derived(projectStore.config.aggregation ?? canonicalGrid());
	const chosen = $derived(
		grid.method === 'canonical' ? (grid.active_grid_name ?? DEFAULT_CANONICAL_GRID) : grid.method!
	);
	const lattice = $derived(lattices.find(({ name }) => name === chosen) ?? null);

	const size = (metres: number) =>
		metres >= 1000 ? `${formatNumber(metres / 1000)} km` : `${formatNumber(metres)} m`;
	const options = $derived([
		{ value: 'legacy_grid', label: m.grid_standard({ size: size(100) }) },
		...lattices.map(({ name, cell_size_m }) => ({
			value: name,
			label: m.grid_worldwide({ size: size(cell_size_m) })
		})),
		// The project's own, when the list could not be read or does not have it.
		...(grid.method === 'canonical' && !grids.isPending && !lattice
			? [{ value: chosen, label: chosen }]
			: []),
		// Only a project file can choose these two.
		...(grid.method === 'metric_regular'
			? [{ value: 'metric_regular', label: m.aggregation_fishnet() }]
			: []),
		...(grid.method === 'raster_pixels'
			? [{ value: 'raster_pixels', label: m.aggregation_pixels() }]
			: [])
	]);

	function choose(value: string): void {
		if (value === chosen) return;
		const { config } = projectStore;
		if (value === 'legacy_grid') return applyGrid(config, value);
		applyGrid(config, 'canonical');
		config.aggregation!.active_grid_name = value;
	}

	const estimate = regionGridEstimateQuery(() =>
		gridEstimateInput(projectStore.config.region as RegionInput, grid, lattice)
	);
	const warning = $derived(estimate.data?.grid_cell_warning);
	const cells = $derived(estimate.data?.estimated_grid_cells);
</script>

<Setting
	id="grid"
	error={grids.isError ? m.grid_list_failed() : null}
	onretry={grids.isError ? () => void grids.refetch() : undefined}
>
	{#snippet children(field)}
		<Select {...field} value={chosen} onvalue={choose} {options} class="max-w-sm" />
		{#if warning}
			<InlineMessage variant="warning" title={m.aggregation_too_fine()} description={warning} />
		{:else if estimate.isError}
			<p class="text-muted-foreground text-xs">{m.region_grid_check_failed_title()}</p>
		{:else if cells != null}
			<p class="text-muted-foreground text-xs">
				{m.aggregation_estimate({ count: formatNumber(cells) })}
			</p>
		{/if}
	{/snippet}
</Setting>
