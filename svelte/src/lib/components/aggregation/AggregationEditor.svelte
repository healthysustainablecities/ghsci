<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { SelectField } from '$lib/components/ui/select';
	import { Input } from '$lib/components/ui/input';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { numberOrNull } from '$lib/utils';
	import { projectStore, disabledThreshold } from '$lib/stores/project.svelte';
	import { regionGridEstimateQuery, type RegionInput } from '$lib/api/queries';
	import { regionPreviewable } from '$lib/region/previewable';

	// The aggregation support — the analysis lattice every grid-grain result
	// reports on (backend: project_config.aggregation, a discriminated union on
	// `method`). Moved out of the Population editor: the lattice is a project
	// choice independent of any source; population is allocated onto it.

	// Seed to backend defaults so the bound controls have real values, and keep
	// the variant's fields consistent as the method changes (mirrors what the
	// backend union makes unrepresentable).
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.aggregation) cfg.aggregation = { method: 'metric_regular', grid_size_m: 100 };
		const agg = cfg.aggregation;
		if (!agg.method) agg.method = 'metric_regular';
		if (agg.method === 'metric_regular' && agg.grid_size_m == null) {
			agg.grid_size_m = 100;
		}
		if (agg.method === 'canonical' && !agg.active_grid_name) {
			agg.active_grid_name = 'g1_mollweide_100m';
		}
		if (agg.method !== 'metric_regular') {
			if (agg.grid_size_m != null) agg.grid_size_m = null;
			if (agg.grid_crs != null) agg.grid_crs = null;
		}
		if (agg.method !== 'canonical' && agg.active_grid_name != null) {
			agg.active_grid_name = null;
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

	// Debounce the grain so keystrokes in the input don't fire a request per
	// digit; the server caches per (region, size) anyway.
	let debouncedSize = $state<number | null>(null);
	$effect(() => {
		const size = agg?.method === 'metric_regular' ? (agg.grid_size_m ?? null) : null;
		const t = setTimeout(() => (debouncedSize = size), 300);
		return () => clearTimeout(t);
	});

	// The region×grain ceiling check. metric_regular uses the draft grain;
	// canonical uses the g1 lattice's fixed 100 m (its loader path enforces the
	// same ceiling). raster_pixels is the streaming legacy-parity path with its
	// own memory profile — no claim made for it.
	const estimateInput = $derived.by(() => {
		if (!regionPreviewable(region)) return null;
		if (agg?.method === 'metric_regular') {
			return debouncedSize != null && debouncedSize > 0
				? { region: region as RegionInput, gridSizeM: debouncedSize }
				: null;
		}
		if (agg?.method === 'canonical') {
			return { region: region as RegionInput, gridSizeM: 100 };
		}
		return null;
	});
	const estimate = regionGridEstimateQuery(() => estimateInput);

	const METHODS = [
		{ value: 'raster_pixels', label: 'Raster pixels (population-native)' },
		{ value: 'metric_regular', label: 'Regular metric grid' },
		{ value: 'canonical', label: 'Canonical 100 m grid' }
	] as const;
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
				<strong>Regular metric grid</strong>: a uniform square fishnet (mass-conserving), comparable
				across regions and rasters. <strong>Canonical grid</strong>: the versioned global 100 m
				lattice, with stable cell identity across datasets and vintages.
				<strong>Raster pixels</strong>: one cell per population-raster pixel — fast, exact, native
				resolution, but the grid changes with the population product.
			{/snippet}
		</SelectField>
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
						const n = numberOrNull(e.currentTarget.value);
						if (n === null || Number.isFinite(n)) agg.grid_size_m = n;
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
