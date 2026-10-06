<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import type { BadgeVariant } from '#lib/components/ui/badge/badge.svelte';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { cn, formatNumber, numberOrNull } from '#lib/utils.js';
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

	// The legacy-parity mode exists to reproduce the published v0 results: offer it
	// only under methodology legacy_v0 — but never hide the option out from under a
	// draft that already carries it (the group would show nothing selected).
	const showLegacy = $derived(
		projectStore.config.methodology === 'legacy_v0' || agg?.method === 'raster_pixels'
	);
	type Method = {
		value: 'canonical' | 'metric_regular' | 'raster_pixels';
		label: string;
		badge: string;
		badgeVariant: BadgeVariant;
		description: string;
	};
	const METHODS = $derived<Method[]>([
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
							'One cell per pixel of the population raster. Only for reproducing results from the first version of GHSCI (v0). The grid changes when the population source changes.'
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
			<RadioGroup.Root
				value={agg.method}
				onValueChange={(v) => (agg.method = v as Method['value'])}
				aria-labelledby="{uid}-type"
				aria-describedby="{uid}-type-hint"
				class="grid gap-2"
			>
				{#each METHODS as option (option.value)}
					<RadioGroup.Item value={option.value}>
						{#snippet child({ props, checked })}
							<button
								{...props}
								aria-labelledby="{uid}-{option.value}-name"
								aria-describedby="{uid}-{option.value}-desc"
								class={cn(
									'focus-visible:ring-ring flex w-full items-start gap-3 rounded-lg border p-3 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none',
									checked ? 'border-primary bg-primary/5' : 'hover:bg-muted/50'
								)}
							>
								<span
									aria-hidden="true"
									class={cn(
										'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border',
										checked ? 'border-primary' : 'border-input'
									)}
								>
									{#if checked}
										<span class="bg-primary size-2 rounded-full"></span>
									{/if}
								</span>
								<span class="min-w-0 space-y-1">
									<span id="{uid}-{option.value}-name" class="flex flex-wrap items-center gap-2">
										<span class="text-sm font-medium">{option.label}</span>
										<Badge variant={option.badgeVariant}>{option.badge}</Badge>
									</span>
									<span id="{uid}-{option.value}-desc" class="text-muted-foreground block text-sm">
										{option.description}
									</span>
								</span>
							</button>
						{/snippet}
					</RadioGroup.Item>
				{/each}
			</RadioGroup.Root>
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
			<p class="text-muted-foreground text-sm">
				Nothing to set here: the cells follow the pixels of your population raster.
			</p>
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
