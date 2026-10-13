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
	const gridMethod = (grid: Method): Version =>
		grid === 'legacy_grid' ? 'legacy_v4_16' : 'legacy_v0';
	function chooseGrid(grid: Method) {
		if (!agg) return;
		agg.method = grid;
		if (method === 'v1') return;
		projectStore.config.methodology = gridMethod(grid);
	}
	// Each choice names the method its grid runs; only a project whose method is not
	// that one (the reviewed method, or a draft from before the grid decided it) says
	// which method it runs instead.
	const METHOD_NAMES: Record<Version, string> = {
		legacy_v4_16: "legacy GHSCI 4.16's method",
		legacy_v0: 'the GHSCI method',
		v1: 'the reviewed GHSCI method'
	};
	const otherMethod = $derived(
		agg?.method && method !== gridMethod(agg.method as Method) ? METHOD_NAMES[method] : null
	);

	// Two choices: Standard (legacy GHSCI's grid) and Custom (the worldwide canonical
	// lattice, any 100 m step to 1 km). The fishnet and plain raster pixels are only
	// shown to a draft that uses them (the group would show nothing selected), and
	// stay on offer for the visit once shown, so clicking away by mistake can be undone.
	let showFishnet = $state(false);
	let showPixels = $state(false);
	$effect(() => {
		if (agg?.method === 'metric_regular') showFishnet = true;
		if (agg?.method === 'raster_pixels') showPixels = true;
	});
	type Method = 'legacy_grid' | 'canonical' | 'metric_regular' | 'raster_pixels';
	const METHODS = $derived<Choice<Method>[]>([
		{
			value: 'legacy_grid',
			label: 'Standard',
			badge: 'Default',
			badgeVariant: 'ok',
			description: "100 m cells in your project's map projection. Matches published GHSCI results."
		},
		{
			value: 'canonical',
			label: 'Custom',
			description:
				'100 m to 1 km cells on one worldwide grid (World Mollweide). Uses the GHSCI method.'
		},
		...(showFishnet
			? [
					{
						value: 'metric_regular' as const,
						label: 'Earlier custom grid',
						description:
							"Cells of any size in your project's map projection. Uses the GHSCI method."
					}
				]
			: []),
		...(showPixels
			? [
					{
						value: 'raster_pixels' as const,
						label: 'Raster pixels',
						badge: 'Legacy',
						badgeVariant: 'attention' as const,
						description: 'One cell per population pixel, for reproducing GHSCI v0 results.'
					}
				]
			: [])
	]);

	function resolutionLabel(cellSizeM: number): string {
		const base = cellSizeM >= 1000 ? `${cellSizeM / 1000} km` : `${cellSizeM} m`;
		return cellSizeM === 100 ? `${base} (recommended)` : base;
	}

	// The earlier custom grid's cell size is a live text field. A size the backend would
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
				<p id="{uid}-type" class="text-sm font-semibold tracking-wide">Grid</p>
				<p id="{uid}-type-hint" class="text-muted-foreground text-sm">
					Changing the grid recalculates every result on the next run.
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

		{#if otherMethod}
			<p class="text-muted-foreground text-sm">This project uses {otherMethod} on this grid.</p>
		{/if}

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
					Smaller cells add detail but take longer to compute.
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
					Smaller cells add detail but take longer to compute.
				</p>
			</div>
		{:else if agg.method === 'legacy_grid'}
			<p class="text-muted-foreground text-sm">
				Cells follow the map projection set in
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
				About {formatNumber(estimate.data.estimated_grid_cells)} cells in your region.
			</p>
		{/if}
	{/if}
</div>
