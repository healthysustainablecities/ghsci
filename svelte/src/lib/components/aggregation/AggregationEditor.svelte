<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import ChoiceGroup, { type Choice } from '#lib/components/settings/ChoiceGroup.svelte';
	import { formatNumber, numberOrNull } from '#lib/utils.js';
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
	//
	// Wording is for someone who has never heard of a lattice, a CRS or a fishnet:
	// each choice says what it is and when to pick it, in the choice itself (a
	// radio group, because the options need explaining and a dropdown hides them),
	// and the settings below are only the selected choice's own.
	const uid = $props.id();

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
		if (agg.method !== 'raster_pixels') {
			delete agg.resample_m;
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

	// The legacy-parity mode exists to reproduce published legacy GHSCI results:
	// offer it only under a legacy methodology — but never hide the option out from
	// under a draft that already carries it (the group would show nothing selected).
	const showLegacy = $derived(
		projectStore.config.methodology === 'legacy_v0' ||
			projectStore.config.methodology === 'legacy_v4_16' ||
			agg?.method === 'raster_pixels'
	);
	type Method = 'canonical' | 'metric_regular' | 'raster_pixels';
	const METHODS = $derived<Choice<Method>[]>([
		{
			value: 'canonical',
			label: 'Standard grid',
			badge: 'Recommended',
			badgeVariant: 'ok',
			description:
				'Square cells on one shared grid for the whole world, so every project uses the same cells. Best for comparing cities and years.'
		},
		{
			value: 'metric_regular',
			label: 'Custom grid',
			badge: 'Advanced',
			badgeVariant: 'outline',
			description:
				'Square cells of a size you choose. Use it if you need a different cell size, or if you upload your own population raster that is not GHS-POP. Its cells are specific to this project.'
		},
		...(showLegacy
			? [
					{
						value: 'raster_pixels' as const,
						label: 'Raster pixels',
						badge: 'Legacy',
						badgeVariant: 'attention' as const,
						description:
							'One cell per pixel of the population raster, or of the 100 m grid legacy GHSCI builds from it. Only for reproducing legacy GHSCI results. The grid changes when the population source changes.'
					}
				]
			: [])
	]);

	function resolutionLabel(cellSizeM: number): string {
		const base = cellSizeM >= 1000 ? `${cellSizeM / 1000} km` : `${cellSizeM} m`;
		return cellSizeM === 100 ? `${base} (recommended)` : base;
	}

	// The Custom grid's cell size is a live text field. A size the backend would
	// reject (zero, negative, not a number) is never stored, so the draft stays
	// runnable; the field says so instead of silently ignoring the keystroke, and
	// goes back to the last good size when you leave it. An empty field is
	// mid-edit, not an error.
	let sizeError = $state(false);
	function onSizeInput(text: string) {
		const n = numberOrNull(text);
		if (agg && agg.method === 'metric_regular' && n !== null && Number.isFinite(n) && n > 0) {
			agg.grid_size_m = n;
			sizeError = false;
		} else {
			sizeError = text.trim() !== '';
		}
	}
	function onSizeBlur(input: HTMLInputElement) {
		const n = numberOrNull(input.value);
		if (n === null || !Number.isFinite(n) || n <= 0) {
			input.value = String(agg?.grid_size_m ?? '');
		}
		sizeError = false;
	}
</script>

<div class="space-y-6">
	{#if agg}
		<div class="space-y-3">
			<div class="space-y-1">
				<p id="{uid}-type" class="text-sm font-semibold tracking-wide">Grid type</p>
				<p id="{uid}-type-hint" class="text-muted-foreground text-sm">
					You can change this later. Your next run recalculates the results on the new grid.
				</p>
			</div>
			<ChoiceGroup
				value={agg.method ?? 'canonical'}
				onValueChange={(v) => (agg.method = v)}
				choices={METHODS}
				labelledby="{uid}-type"
				describedby="{uid}-type-hint"
			/>
		</div>

		<!-- Only the selected grid's own settings: nothing here applies to the others. -->
		{#if agg.method === 'canonical' && gridItems.length}
			<SelectField
				label="Cell size"
				labelClass="text-sm font-semibold tracking-wide"
				value={agg.active_grid_name ?? 'g1_mollweide_100m'}
				onvalue={(name: string) => (agg.active_grid_name = name)}
				options={gridItems.map((g) => ({ value: g.name, label: resolutionLabel(g.cell_size_m) }))}
			>
				{#snippet description()}
					Smaller cells show more detail but take longer to compute. 100 m suits most cities.
					200–500 m is much faster and usually gives very similar accessibility results.
				{/snippet}
			</SelectField>
		{:else if agg.method === 'metric_regular'}
			<div class="space-y-2">
				<Label for="{uid}-size" class="text-sm font-semibold tracking-wide">
					Cell size (metres)
				</Label>
				<Input
					id="{uid}-size"
					type="number"
					inputmode="decimal"
					min="1"
					step="any"
					class="w-32"
					value={agg.grid_size_m ?? ''}
					aria-invalid={sizeError ? 'true' : undefined}
					aria-describedby={sizeError ? '{uid}-size-error {uid}-size-help' : '{uid}-size-help'}
					oninput={(e) => onSizeInput(e.currentTarget.value)}
					onblur={(e) => onSizeBlur(e.currentTarget)}
				/>
				{#if sizeError}
					<p id="{uid}-size-error" class="text-destructive text-xs">
						Enter a cell size above 0 metres.
					</p>
				{/if}
				<p id="{uid}-size-help" class="text-muted-foreground text-xs">
					The width of each square cell. 100 m is a good start; 250–300 m is faster and usually
					gives very similar accessibility results.
				</p>
			</div>
		{:else if agg.method === 'raster_pixels'}
			<div class="flex items-start justify-between gap-3">
				<div class="space-y-1">
					<span id="{uid}-resample" class="text-sm font-semibold tracking-wide">
						Legacy GHSCI's 100 m grid
					</span>
					<p id="{uid}-resample-help" class="text-muted-foreground text-xs">
						Legacy GHSCI does not use the raster's own pixels. It redraws them as 100 m squares in
						the map projection your project measures distances in, adding up the people in each
						square. Turn this on to reproduce its population figures; off, each cell is one pixel of
						your raster.
					</p>
				</div>
				<Switch
					aria-labelledby="{uid}-resample"
					aria-describedby="{uid}-resample-help"
					checked={agg.resample_m != null}
					onCheckedChange={(on) => {
						if (on) agg.resample_m = 100;
						else delete agg.resample_m;
					}}
				/>
			</div>
		{/if}

		{#if estimate.data?.grid_cell_warning}
			<InlineMessage
				variant="warning"
				title="This grid is too fine for your region"
				description={estimate.data.grid_cell_warning}
			/>
		{:else if estimate.data?.estimated_grid_cells != null}
			<p class="text-muted-foreground text-sm">
				Your region has about {formatNumber(estimate.data.estimated_grid_cells)} cells at this cell size.
			</p>
		{/if}
	{/if}
</div>
