<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import ChoiceGroup, { type Choice } from '#lib/components/settings/ChoiceGroup.svelte';
	import { formatNumber, numberOrNull } from '#lib/utils.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import {
		projectStore,
		disabledThreshold,
		legacyGrid,
		type ProjectDraftConfig
	} from '#lib/stores/project.svelte.js';
	import { DEFAULT_CANONICAL_GRID, DEFAULT_FISHNET_SIZE_M } from '#lib/stores/project/defaults.js';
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
		if (!cfg.aggregation?.method) cfg.aggregation = legacyGrid();
		const agg = cfg.aggregation;
		if (agg.method === 'metric_regular' && agg.grid_size_m == null) {
			agg.grid_size_m = DEFAULT_FISHNET_SIZE_M;
		}
		if (agg.method === 'canonical' && !agg.active_grid_name) {
			agg.active_grid_name = DEFAULT_CANONICAL_GRID;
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
		if (agg.method !== 'legacy_grid') {
			delete agg.cell_size_m;
		}
		// Cross-section forcing (owned here because it reacts to THIS knob):
		// rounding is a plain raster-pixels option (legacy GHSCI's grid always
		// stores whole people), and canonical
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

	// The grid also decides the method (backend: project_config.methodology, one
	// switch resolved to a frozen MethodologyPolicy; each method's results are kept
	// apart): legacy GHSCI's grid runs legacy GHSCI 4.16, whose figures need that
	// grid, and leaving it runs the GHSCI method. A project on the reviewed method
	// keeps it on every grid: it is offered nowhere else.
	type Version = NonNullable<ProjectDraftConfig['methodology']>;
	const method = $derived<Version>(projectStore.config.methodology ?? 'legacy_v4_16');
	function chooseGrid(grid: Method) {
		if (!agg) return;
		agg.method = grid;
		if (method === 'v1') return;
		projectStore.config.methodology = grid === 'legacy_grid' ? 'legacy_v4_16' : 'legacy_v0';
	}

	// Plain raster pixels exist only to reproduce published GHSCI v0 results, so
	// they are offered under that method — and never hidden from a draft that
	// already uses them (the group would show nothing selected).
	const showPixels = $derived(
		projectStore.config.methodology === 'legacy_v0' || agg?.method === 'raster_pixels'
	);
	type Method = 'legacy_grid' | 'canonical' | 'metric_regular' | 'raster_pixels';
	const METHODS = $derived<Choice<Method>[]>([
		{
			value: 'legacy_grid',
			label: "Legacy GHSCI's grid",
			badge: 'Default',
			badgeVariant: 'ok',
			description:
				"100 m squares in your project's map projection, with legacy GHSCI 4.16's method: your population figures, your street network, its intersections and your walking sample points come out as legacy GHSCI computes them."
		},
		{
			value: 'canonical',
			label: 'Standard grid',
			description:
				'Square cells on one shared grid for the whole world, so every project uses the same cells. Best for comparing cities and years. Uses the GHSCI method, with exact population counts.'
		},
		{
			value: 'metric_regular',
			label: 'Custom grid',
			badge: 'Advanced',
			badgeVariant: 'outline',
			description:
				'Square cells of a size you choose. Use it if you need a different cell size, or if you upload your own population raster that is not GHS-POP. Its cells are specific to this project. Uses the GHSCI method, with exact population counts.'
		},
		...(showPixels
			? [
					{
						value: 'raster_pixels' as const,
						label: 'Raster pixels',
						badge: 'Legacy',
						badgeVariant: 'attention' as const,
						description:
							'One cell per pixel of the population raster. Only for reproducing published GHSCI v0 results. The grid changes when the population source changes.'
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
					You can change this later. Your next run recalculates every result with the new grid and
					its method.
				</p>
			</div>
			<ChoiceGroup
				value={agg.method ?? 'legacy_grid'}
				onValueChange={chooseGrid}
				choices={METHODS}
				labelledby="{uid}-type"
				describedby="{uid}-type-hint"
			/>
		</div>

		<!-- What the project's method does: the method is no setting of its own. -->
		<p class="text-muted-foreground text-sm">
			{#if method === 'legacy_v4_16'}
				Legacy GHSCI 4.16's method counts your study area's population as legacy GHSCI does: every
				grid cell that touches the area counts in full, and the density is a whole number. It also
				draws the buffer around the area with the corner shape legacy GHSCI used, and builds the
				street network as legacy GHSCI did, which decides where the walking sample points sit along
				each street and drops very short dead-end streets. Street intersections are then counted on
				that network, as legacy GHSCI counts them, and the walking sample points follow its rules:
				none on trunk roads or inside parks and gardens, one where several streets meet, and
				distances in whole metres. The walk to the nearest park, shop or stop is measured as legacy
				GHSCI measures it: at most 500 m along the streets, in whole metres. Shops, stops and
				restaurants are placed as legacy GHSCI places them: the centre of a building, not a point
				inside it. Parks and gardens are read from OpenStreetMap as legacy GHSCI reads them: a park
				drawn in several pieces counts piece by piece, and a space is large when it is over 1.5
				hectares. How often a bus or tram stop is served is counted as legacy GHSCI counts it: from
				the number of departures in the time window, with its last minute left out. A place type
				that nobody can reach, say a city with no convenience store in reach of any point, gets no
				access score at all, not a score of zero. The access figure of a map square is the share of
				its walking sample points that reach the place type, as in legacy GHSCI, not a single point.
				A map square is kept only if at least a tenth of it lies inside your study area, as in
				legacy GHSCI: squares with less have no figures and weigh nothing in the city's. The city's
				figures weigh each square by everyone who lives in it, as legacy GHSCI does, not by the part
				of them inside your study area. A square's area is its flat area in your project's
				projection, as in legacy GHSCI. A very large region is refused for now: choose another grid
				for it.
			{:else if method === 'legacy_v0'}
				This project uses the GHSCI method: exact population counts (a grid cell cut by the edge of
				your study area counts only the people living inside it), and GHSCI's own street network and
				intersections. Population figures differ slightly from legacy GHSCI's (about 1% in Las
				Palmas), and so do the results built on the street network.
			{:else}
				This project uses the reviewed method: the GHSCI method with the corrections from its 2026
				review. Its figures differ from published GHSCI results.
			{/if}
		</p>

		<!-- Only the selected grid's own settings: nothing here applies to the others. -->
		{#if agg.method === 'canonical' && gridItems.length}
			<SelectField
				label="Cell size"
				labelClass="text-sm font-semibold tracking-wide"
				value={agg.active_grid_name ?? DEFAULT_CANONICAL_GRID}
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
					aria-describedby={sizeError ? `${uid}-size-error ${uid}-size-help` : `${uid}-size-help`}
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
		{:else if agg.method === 'legacy_grid'}
			<p class="text-muted-foreground text-sm">
				The squares follow your project's map projection, set under
				<a class="underline underline-offset-2" href={settingsHref(projectStore.id, 'region')}
					>Region</a
				>.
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
