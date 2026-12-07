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
		canonicalGrid,
		DEFAULT_METHODOLOGY,
		disabledThreshold,
		type ProjectDraftConfig
	} from '#lib/stores/project.svelte.js';
	import { DEFAULT_CANONICAL_GRID, DEFAULT_FISHNET_SIZE_M } from '#lib/stores/project/defaults.js';
	import {
		catalogGridsQuery,
		regionGridEstimateQuery,
		type RegionInput
	} from '#lib/api/queries.js';
	import { gridEstimateInput, type GridLattice } from '#lib/region/gridEstimate.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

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
		if (!cfg.aggregation?.method) cfg.aggregation = canonicalGrid();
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
	const method = $derived<Version>(projectStore.config.methodology ?? DEFAULT_METHODOLOGY);
	const gridMethod = (grid: Method): Version =>
		grid === 'legacy_grid' ? 'legacy_v4_16' : 'legacy_v0';
	function chooseGrid(grid: Method) {
		if (!agg) return;
		agg.method = grid;
		if (method === 'v1') return;
		projectStore.config.methodology = gridMethod(grid);
	}
	// The choices name no method; only a project whose method is not its grid's (the
	// reviewed method, or a draft from before the grid decided it) says which it runs.
	const METHOD_NOTES: Record<Version, () => string> = {
		legacy_v4_16: m.aggregation_method_legacy_v4_16,
		legacy_v0: m.aggregation_method_legacy_v0,
		v1: m.aggregation_method_v1
	};
	const otherMethod = $derived(
		agg?.method && method !== gridMethod(agg.method as Method) ? METHOD_NOTES[method]() : null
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
			label: m.aggregation_standard(),
			description: m.aggregation_standard_description()
		},
		{
			value: 'canonical',
			label: m.aggregation_custom(),
			badge: m.aggregation_badge_default(),
			badgeVariant: 'ok',
			description: m.aggregation_custom_description()
		},
		...(showFishnet
			? [
					{
						value: 'metric_regular' as const,
						label: m.aggregation_fishnet(),
						description: m.aggregation_fishnet_description()
					}
				]
			: []),
		...(showPixels
			? [
					{
						value: 'raster_pixels' as const,
						label: m.aggregation_pixels(),
						badge: m.aggregation_badge_legacy(),
						badgeVariant: 'attention' as const,
						description: m.aggregation_pixels_description()
					}
				]
			: [])
	]);

	function resolutionLabel(cellSizeM: number): string {
		const base =
			cellSizeM >= 1000
				? m.aggregation_cell_km({ size: String(cellSizeM / 1000) })
				: m.aggregation_cell_m({ size: String(cellSizeM) });
		return cellSizeM === 100 ? m.aggregation_cell_recommended({ size: base }) : base;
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
				<p id="{uid}-type" class="text-sm font-semibold tracking-wide">
					{m.aggregation_grid_heading()}
				</p>
				<p id="{uid}-type-hint" class="text-muted-foreground text-sm">
					{m.aggregation_grid_hint()}
				</p>
			</div>
			<ChoiceGroup
				value={agg.method ?? 'canonical'}
				onValueChange={chooseGrid}
				choices={METHODS}
				labelledby="{uid}-type"
				describedby="{uid}-type-hint"
			/>
		</div>

		{#if otherMethod}
			<p class="text-muted-foreground text-sm">{otherMethod}</p>
		{/if}

		<!-- Only the selected grid's own settings: nothing here applies to the others. -->
		{#if agg.method === 'canonical' && gridItems.length}
			<SelectField
				label={m.aggregation_cell_size()}
				labelClass="text-sm font-semibold tracking-wide"
				value={agg.active_grid_name ?? DEFAULT_CANONICAL_GRID}
				onvalue={(name: string) => (agg.active_grid_name = name)}
				options={gridItems.map((g) => ({ value: g.name, label: resolutionLabel(g.cell_size_m) }))}
			>
				{#snippet description()}
					{m.aggregation_cell_size_hint()}
				{/snippet}
			</SelectField>
		{:else if agg.method === 'metric_regular'}
			<div class="space-y-2">
				<Label for="{uid}-size" class="text-sm font-semibold tracking-wide">
					{m.aggregation_cell_size_metres()}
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
						{m.aggregation_cell_size_error()}
					</p>
				{/if}
				<p id="{uid}-size-help" class="text-muted-foreground text-xs">
					{m.aggregation_cell_size_hint()}
				</p>
			</div>
		{:else if agg.method === 'legacy_grid'}
			{@const [before, after] = around((region) => m.aggregation_projection_note({ region }))}
			<p class="text-muted-foreground text-sm">
				{before}<a
					class="underline underline-offset-2"
					href={settingsHref(projectStore.id, 'region')}
				>
					{m.settings_section_region()}
				</a>{after}
			</p>
		{/if}

		{#if estimate.data?.grid_cell_warning}
			<InlineMessage
				variant="warning"
				title={m.aggregation_too_fine()}
				description={estimate.data.grid_cell_warning}
			/>
		{:else if estimate.data?.estimated_grid_cells != null}
			<p class="text-muted-foreground text-sm">
				{m.aggregation_estimate({ count: formatNumber(estimate.data.estimated_grid_cells) })}
			</p>
		{/if}
	{/if}
</div>
