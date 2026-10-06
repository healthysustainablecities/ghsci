<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { numberOrNull } from '#lib/utils.js';
	import { projectStore, disabledThreshold } from '#lib/stores/project.svelte.js';
	import {
		catalogGridsQuery,
		regionGridEstimateQuery,
		type RegionInput
	} from '#lib/api/queries.js';
	import { gridEstimateInput, type GridLattice } from '#lib/region/gridEstimate.js';

	// The aggregation support — the analysis lattice every grid-grain result
	// reports on (backend: project_config.aggregation, a discriminated union on
	// `method`). Moved out of the Population editor: the lattice is a project
	// choice independent of any source; population is allocated onto it.

	// Seed to backend defaults so the bound controls have real values, and keep
	// the variant's fields consistent as the method changes (mirrors what the
	// backend union makes unrepresentable).
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.aggregation) {
			cfg.aggregation = { method: 'canonical', active_grid_name: 'g1_mollweide_100m' };
		}
		const agg = cfg.aggregation;
		if (!agg.method) agg.method = 'canonical';
		if (agg.method === 'metric_regular' && agg.grid_size_m == null) {
			agg.grid_size_m = 100;
		}
		if (agg.method === 'canonical' && !agg.active_grid_name) {
			agg.active_grid_name = 'g1_mollweide_100m';
		}
		// REMOVE the other variants' keys, never null them: the draft is saved verbatim
		// and the backend union is strict (extra="forbid"), so `active_grid_name: null`
		// on a fishnet is "Extra inputs are not permitted" and the project stops being
		// runnable with nothing on screen saying why.
		if (agg.method !== 'metric_regular') {
			delete agg.grid_size_m;
			delete agg.grid_crs;
		}
		if (agg.method !== 'canonical') {
			delete agg.active_grid_name;
		}
		// Cross-section forcing (owned here because it reacts to THIS knob):
		// rounding is a raster-pixels compatibility option, and canonical
		// ingestion keeps the complete lattice — the loader rejects both combos
		// at apply, so don't let them sit in the draft until launch.
		const pop = cfg.population;
		if (pop) {
			if (agg.method !== 'raster_pixels' && pop.round_value) pop.round_value = false;
			if (agg.method === 'canonical' && pop.threshold?.enabled) {
				pop.threshold = disabledThreshold();
			}
		}
	});
	const agg = $derived(projectStore.config.aggregation);
	const region = $derived(projectStore.config.region as RegionInput | null | undefined);

	// The registered canonical lattices — the resolution ladder the Standard
	// grid renders (the grid registry is the single source of truth). The
	// endpoint serves a plain payload (no generated response model), so this
	// is the one documented boundary type for it.
	const grids = catalogGridsQuery();
	const gridItems = $derived(
		((grids.data as { items?: GridLattice[] } | undefined)?.items ?? []) as GridLattice[]
	);
	const selectedGrid = $derived(gridItems.find((g) => g.name === agg?.active_grid_name) ?? null);

	// Debounce the fishnet grain so keystrokes don't fire a request per digit;
	// the server caches per (region, size) anyway.
	let debouncedSize = $state<number | null>(null);
	$effect(() => {
		const size = agg?.method === 'metric_regular' ? (agg.grid_size_m ?? null) : null;
		const t = setTimeout(() => (debouncedSize = size), 300);
		return () => clearTimeout(t);
	});

	// The region×grain ceiling check, shared with the Region tab so both quote the
	// same number. This tab passes the DEBOUNCED grain because its grain is a live
	// text field.
	const estimateInput = $derived(
		gridEstimateInput(region, agg ?? null, debouncedSize, selectedGrid)
	);
	const estimate = regionGridEstimateQuery(() => estimateInput);

	// The legacy-parity mode exists for byte-parity with the published v0
	// results: offer it only under methodology legacy_v0 — but never hide the
	// option out from under a draft that already carries it (a select whose
	// value is missing from its options renders blank).
	const showLegacy = $derived(
		projectStore.config.methodology === 'legacy_v0' || agg?.method === 'raster_pixels'
	);
	const METHODS = $derived([
		{ value: 'canonical', label: 'Standard grid (recommended)' },
		{ value: 'metric_regular', label: 'Custom fishnet (advanced)' },
		...(showLegacy ? [{ value: 'raster_pixels', label: 'Raster pixels (legacy parity)' }] : [])
	]);

	function resolutionLabel(cellSizeM: number): string {
		const base = cellSizeM >= 1000 ? `${cellSizeM / 1000} km` : `${cellSizeM} m`;
		return cellSizeM === 100 ? `${base} (recommended)` : base;
	}
</script>

<div class="space-y-6">
	{#if agg}
		<SelectField
			label="Grid method"
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={agg.method}
			options={METHODS}
		>
			{#snippet description()}
				<strong>Standard grid</strong>: the versioned global lattice, with stable cell identity
				across datasets, vintages and cities — pick a resolution below.
				<strong>Custom fishnet</strong>: a uniform square grid of any cell size in a metric CRS of
				your choice (mass-conserving, project-local identity).
				{#if showLegacy}
					<strong>Raster pixels</strong>: one cell per population-raster pixel — byte-parity with
					the published v0 results; the grid changes with the population product.
				{/if}
			{/snippet}
		</SelectField>
		{#if agg.method === 'canonical' && gridItems.length}
			<SelectField
				label="Resolution"
				labelClass="text-sm font-semibold tracking-wide"
				value={agg.active_grid_name ?? 'g1_mollweide_100m'}
				onvalue={(name: string) => (agg.active_grid_name = name)}
				options={gridItems.map((g) => ({ value: g.name, label: resolutionLabel(g.cell_size_m) }))}
			>
				{#snippet description()}
					Cell size of the standard lattice. 100 m matches the published GHSCI method; 200–500 m is
					already method-insensitive for population-weighted access indicators and computes far
					fewer cells.
				{/snippet}
			</SelectField>
		{/if}
		{#if agg.method === 'metric_regular'}
			<div class="space-y-2">
				<Label for="agg-grid-size" class="text-sm font-semibold tracking-wide">Cell size (m)</Label>
				<Input
					id="agg-grid-size"
					type="number"
					min="1"
					step="any"
					class="w-32"
					value={agg.grid_size_m ?? ''}
					oninput={(e) => {
						// A size the backend rejects (zero, negative, empty) is not stored: the
						// draft stays valid and the field shows the last good size.
						const n = numberOrNull(e.currentTarget.value);
						if (n !== null && Number.isFinite(n) && n > 0) agg.grid_size_m = n;
					}}
				/>
				<p class="text-muted-foreground text-xs">
					Side length of each square cell, in metres. 100 m is typical; 250–300 m is already
					method-insensitive for population-weighted access indicators.
				</p>
			</div>
		{/if}
		{#if estimate.data?.grid_cell_warning}
			<InlineMessage
				variant="warning"
				title="Grid too fine for this region"
				description={estimate.data.grid_cell_warning}
			/>
		{:else if estimate.data?.estimated_grid_cells != null}
			<p class="text-muted-foreground text-xs">
				≈ {estimate.data.estimated_grid_cells.toLocaleString()} grid cells on the current region.
			</p>
		{/if}
	{/if}
</div>
