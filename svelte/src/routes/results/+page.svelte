<script lang="ts">
	// Results: a project-scoped, hybrid map + panel view for exploring computed
	// indicator results. The map + distribution chart are linked by a shared
	// `selection` rune; the metric picker switches which indicator they show.
	//
	// Shows COMPUTED INDICATORS only (no raw-count fallback): the first renderable
	// indicator is auto-selected, and its per-feature values are fetched from the
	// values endpoint, joined onto its result-grain geometry (grid_cell polygons or
	// sample_point dots), with the scale computed client-side from those values.
	// With nothing computed yet, the page prompts to compute indicators.
	//
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { analysisStateQuery, resultsViewable } from '$lib/api/analysis';
	import { isViewableResultItem, projectIndicatorsQuery } from '$lib/api/indicators';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { catalogMetricsQuery } from '$lib/api/metrics';
	import type { MetricFamily } from '$lib/api/metrics';
	import { layerGeojsonQuery, layersManifestQuery } from '$lib/api/layers';
	import { resultValuesQuery } from '$lib/api/results';
	import { HeldFrame } from '$lib/async/heldFrame.svelte';
	import { aoiBounds } from '$lib/components/map/aoi';
	import { choroplethScale } from '$lib/choropleth';
	import GraduatedLegend from '$lib/components/explore/GraduatedLegend.svelte';
	import { paletteRamp } from '$lib/components/explore/palettes';
	import { GRAIN_LABELS } from '$lib/components/indicators/families';
	import { groupByFamily } from '$lib/components/indicators/logical';
	import BenchmarkCard from '$lib/components/results/BenchmarkCard.svelte';
	import DistributionChart from '$lib/components/results/DistributionChart.svelte';
	import ExportMenu from '$lib/components/results/ExportMenu.svelte';
	import MetricCombobox from '$lib/components/results/MetricCombobox.svelte';
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { Spinner } from '$lib/components/ui/spinner';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';

	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	// No top-bar action on this page — clear any left by the previous route.
	$effect(() => {
		topbar.clear();
	});

	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);
	const metricsQuery = catalogMetricsQuery();
	const analysisState = analysisStateQuery(projectId);

	const m = $derived(manifest.data);
	const gridLayer = $derived(
		m?.layers.find((l) => l.type_slug === 'grid_cell' && l.choropleth_attribute) ?? null
	);
	const ready = $derived(!!m?.has_data && !!gridLayer);
	const analysis = $derived(analysisState.data);

	// Results exist ONLY when a current indicator run produced renderable values.
	// Stale/missing/in-progress → results are not there: leave for /indicators
	// (which shows 0/N + Compute). Same predicate the nav gate uses, so a manual
	// /results URL can't linger on absent or out-of-date results.
	const viewable = $derived(resultsViewable(listing.data?.items ?? [], analysis));
	$effect(() => {
		if (projectStore.resuming || !projectStore.id) return;
		// Decide only once the verdict + catalog have resolved (avoid a premature
		// bounce on first paint before the queries land).
		if (manifest.isPending || listing.isPending || analysisState.isPending) return;
		if (!viewable) {
			toast.info('No results to explore yet — compute indicators first.');
			goto('/indicators');
		}
	});

	// The map↔chart link + metric selection. Reset when the open project changes.
	const selection = new ResultsSelection();
	// The on-screen frame: the last fully-loaded (metric + geometry + values) snapshot,
	// swapped atomically — one mechanism for every transition (see the sync effect below).
	type ResultFrame = {
		item: IndicatorListItem;
		grain: 'grid_cell' | 'sample_point';
		geojson: GeoJSON.FeatureCollection;
		valueById: Record<string, number>;
	};
	const view = new HeldFrame<string, ResultFrame>();
	let lastPid: string | null = null;
	$effect(() => {
		const id = projectStore.id;
		if (id !== lastPid) {
			lastPid = id;
			selection.clear();
			view.reset(); // a new project has different geometry + values — drop the old frame
		}
	});

	// Viewable: computed numeric indicators at any grain the explorer can show —
	// grid_cell / sample_point (map choropleth/points) or region (a city KPI).
	const viewableItems = $derived((listing.data?.items ?? []).filter(isViewableResultItem));
	const itemBySlug = $derived(new Map(viewableItems.map((it) => [it.slug, it])));

	// Collapse the catalog's per-grain slugs into ONE entry per metric — "access to
	// open space" is one indicator viewed at sample_point / grid_cell / region —
	// keeping only the grains that have a computed result. The family structure comes
	// from the backend /catalog/metrics projection. A family is offered only if it
	// has a MAP grain (grid_cell/sample_point); region then rides along as a KPI grain
	// in the selector. (Region-ONLY metrics, e.g. covariates, stay out for now.)
	type GrainOption = { grain: string; item: IndicatorListItem };
	type RenderableFamily = {
		key: string;
		name: string;
		category: string | null;
		default_grain: string;
		options: GrainOption[];
	};
	const renderableFamilies = $derived<RenderableFamily[]>(
		(metricsQuery.data?.items ?? [])
			.map((f: MetricFamily) => ({
				key: f.key,
				name: f.name,
				category: f.category,
				default_grain: f.default_grain,
				options: f.grains
					.map((g) => ({ grain: g.grain, item: itemBySlug.get(g.slug) }))
					.filter((o): o is GrainOption => o.item !== undefined)
			}))
			.filter((f) => f.options.some((o) => o.grain === 'grid_cell' || o.grain === 'sample_point'))
	);
	const familyByKey = $derived(new Map(renderableFamilies.map((f) => [f.key, f])));

	function defaultOption(f: RenderableFamily): GrainOption {
		return f.options.find((o) => o.grain === f.default_grain) ?? f.options[0];
	}

	// One synthetic picker row per family: reuse MetricCombobox (it groups by
	// category + shows name/unit) by passing the default grain's item with the
	// family id as its slug and the family's clean name. onSelect carries the key.
	const familyItems = $derived<IndicatorListItem[]>(
		renderableFamilies.map((f) => ({ ...defaultOption(f).item, slug: f.key, name: f.name }))
	);

	// selection.selectedSlug is a REAL indicator slug; the active family is the one
	// whose grains include it (drives the picker label + grain selector).
	const currentFamily = $derived<RenderableFamily | null>(
		renderableFamilies.find((f) => f.options.some((o) => o.item.slug === selection.selectedSlug)) ??
			null
	);
	const selectedItem = $derived(
		selection.selectedSlug ? (itemBySlug.get(selection.selectedSlug) ?? null) : null
	);
	// Auto-select the first metric in the picker's DISPLAY order (category rank, then
	// name — the same groupByFamily ordering MetricCombobox shows), then resolve it to
	// its default grain's item.
	const firstFamilyKey = $derived(groupByFamily(familyItems)[0]?.rows[0]?.slug ?? null);
	const firstMetricItem = $derived(
		firstFamilyKey && familyByKey.has(firstFamilyKey)
			? defaultOption(familyByKey.get(firstFamilyKey)!).item
			: null
	);

	function selectFamily(key: string | null): void {
		const fam = key ? familyByKey.get(key) : null;
		if (fam) {
			const opt = defaultOption(fam);
			selection.selectMetric(opt.item.slug, opt.item.result_set_id ?? null);
		}
	}
	function selectGrain(grain: string): void {
		const opt = currentFamily?.options.find((o) => o.grain === grain);
		if (opt) selection.selectMetric(opt.item.slug, opt.item.result_set_id ?? null);
	}
	// No raw-count default: auto-select the first computed indicator when nothing
	// valid is selected (also re-selects if the chosen slug vanishes from the list).
	// AND: when a recompute mints a new result_set id for the SAME selected slug,
	// point the selection at it — the values endpoint is keyed by id, so otherwise
	// the page would keep painting the stale result set until a manual reload.
	$effect(() => {
		if (selectedItem) {
			if (
				selectedItem.result_set_id &&
				selectedItem.result_set_id !== selection.selectedResultSetId
			) {
				selection.refreshResultSetId(selectedItem.result_set_id);
			}
			return;
		}
		const first = firstMetricItem;
		if (first && first.slug !== selection.selectedSlug) {
			selection.selectMetric(first.slug, first.result_set_id ?? null);
		}
	});
	// The geometry layer to paint: the selected indicator's grain, else grid_cell.
	const grain = $derived<'grid_cell' | 'sample_point'>(
		selectedItem?.result_grain === 'sample_point' ? 'sample_point' : 'grid_cell'
	);
	// Region grain is a whole-city KPI, not a map layer — branch the render + panel.
	const isRegion = $derived(selectedItem?.result_grain === 'region');

	// Default the distribution chart per grain (violin reads dense per-point
	// metrics better than bars); re-defaults on a grain change, the toggle overrides.
	const chartKind = $derived(selection.chartKind);
	const axisScale = $derived(selection.axisScale);
	const binCount = $derived(selection.binCount);
	const CHART_KINDS: { k: 'hist' | 'violin'; label: string }[] = [
		{ k: 'hist', label: 'Bars' },
		{ k: 'violin', label: 'Violin' }
	];
	const AXIS_SCALES: { k: 'linear' | 'log'; label: string }[] = [
		{ k: 'linear', label: 'Lin' },
		{ k: 'log', label: 'Log' }
	];
	let lastGrain: string | null = null;
	$effect(() => {
		const g = grain;
		if (g !== lastGrain) {
			lastGrain = g;
			selection.setChartKind(g === 'sample_point' ? 'violin' : 'hist');
		}
	});

	// Geometry for the active grain (refetched when the grain changes); the chosen
	// indicator's values (only when one is selected — the factory gates on the id).
	const geomGeojson = layerGeojsonQuery(
		projectId,
		() => grain,
		() => ready && !isRegion
	);

	// The map frames the UNBUFFERED analysis region. Derive its bounds from the
	// same `region` GeoJSON the AOI layer draws (shared TanStack key → one fetch),
	// filtered to the real boundary (no buffer halo on Results).
	const regionLayer = layerGeojsonQuery(
		projectId,
		() => 'region',
		() => ready
	);
	const regionBounds = $derived(aoiBounds(regionLayer.data, false));
	const valuesQuery = resultValuesQuery(projectId, () => selection.selectedResultSetId);
	// Commit a new painted frame ONLY when the selected metric is fully ready: its values
	// (for this result_set) AND its grain's geometry, both settled. Until then `view`
	// keeps the previous frame on screen, so every switch (same- OR cross-grain) and
	// recompute swaps atomically in one paint — never blanking. The reusable HeldFrame
	// controller ($lib/async/heldFrame.svelte.ts) owns this; the map reads only the
	// committed frame, never in-flight query data.
	function finiteValues(vals: Record<string, number | null>): Record<string, number> {
		const out: Record<string, number> = {};
		for (const [fid, v] of Object.entries(vals ?? {})) {
			if (typeof v === 'number' && Number.isFinite(v)) out[fid] = v;
		}
		return out;
	}

	// Region (city KPI) path: the SAME values endpoint (keyed by result_set), shown
	// as a single number instead of a map frame. One region feature → one value;
	// multiple → their mean (a reasonable city summary). Its own loading flag, since
	// the frame pipeline (and its `metricLoading`) doesn't run for region.
	const regionReady = $derived(
		isRegion &&
			!!selectedItem &&
			valuesQuery.data?.result_set_id === selection.selectedResultSetId &&
			!valuesQuery.isFetching
	);
	const regionValueList = $derived(
		regionReady ? Object.values(finiteValues(valuesQuery.data!.values)) : []
	);
	const regionValue = $derived(
		regionValueList.length
			? regionValueList.reduce((a, b) => a + b, 0) / regionValueList.length
			: null
	);
	const regionLoadingState = $derived(isRegion && !regionReady);
	function formatKpi(v: number | null): string {
		return v === null ? '—' : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
	}

	$effect(() => {
		const rsid = selection.selectedResultSetId;
		const ready =
			!isRegion &&
			!!selectedItem &&
			valuesQuery.data?.result_set_id === rsid &&
			!!geomGeojson.data &&
			!geomGeojson.isFetching;
		view.sync(rsid, ready, () => ({
			item: selectedItem!,
			grain,
			geojson: geomGeojson.data!,
			valueById: finiteValues(valuesQuery.data!.values)
		}));
	});

	// Map + legend + scale read the COMMITTED frame, so they're always a coherent unit
	// and swap together; the panel title + picker show the pending selection.
	const frame = $derived(view.current);
	const metricLoading = $derived(view.isLoading);
	const switching = $derived(view.isStale);
	const values = $derived(frame ? Object.values(frame.valueById) : []);
	const paintedGrain = $derived<'grid_cell' | 'sample_point'>(frame?.grain ?? grain);
	const paintedLabel = $derived(
		(frame
			? (renderableFamilies.find((f) => f.options.some((o) => o.item.slug === frame.item.slug))
					?.name ?? frame.item.name)
			: '') || ''
	);
	const paintedUnit = $derived(frame?.item.unit ?? '');

	// One scale shared by map + legend + chart: the shared client classifier over the
	// PAINTED frame's values, honouring the same method + class count + palette prefs as
	// the Explore map.
	const scale = $derived(
		choroplethScale(
			values,
			prefsStore.prefs.classification,
			paletteRamp(prefsStore.prefs.palette, prefsStore.prefs.classification.classes)
		)
	);

	const metricLabel = $derived(currentFamily?.name ?? selectedItem?.name ?? '');
	const metricUnit = $derived(selectedItem?.unit ?? '');
	const metricCaption = $derived(
		!selectedItem
			? ''
			: isRegion
				? `whole city${selectedItem.unit ? ` · ${selectedItem.unit}` : ''}`
				: `per ${grain.replace('_', ' ')}${selectedItem.unit ? ` · ${selectedItem.unit}` : ''}`
	);
</script>

<svelte:head><title>GHSCI — Results</title></svelte:head>

<div class="relative h-full">
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if manifest.isPending || listing.isPending || analysisState.isPending}
		<LoadingState message="Loading results…" />
	{:else if manifest.isError}
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			Could not load results. Is the backend running?
		</div>
	{:else if viewable}
		{@render resultsView()}
	{:else}
		<!-- Not current → results are treated as absent; the effect above redirects
			 to /indicators (which shows 0/N + the Compute action). -->
	{/if}
</div>

{#snippet resultsView()}
	<!-- Hybrid layout: linked map on the left, results panel on the right. -->
	<div class="flex h-full">
		<div class="relative min-w-0 flex-1">
			<ResultsMap
				projectId={projectStore.id}
				geojson={isRegion ? undefined : frame?.geojson}
				valueById={isRegion ? {} : (frame?.valueById ?? {})}
				{scale}
				grain={paintedGrain}
				filterToValues={!isRegion && !!frame}
				hideZeroValue={frame?.item.slug === 'population_per_sqkm'}
				metricLabel={isRegion ? metricLabel : paintedLabel}
				metricUnit={paintedUnit}
				pending={isRegion ? false : switching}
				{regionBounds}
				regionLoading={regionLayer.isPending}
				{selection}
			/>
			<!-- Floating legend over the map (Felt/Kepler style); non-interactive so it
						 never steals map drags. Shown only when a frame is painted; describes that
						 committed frame (paintedLabel) and dims in sync with the map while a newer
						 metric is loading. -->
			{#if frame && !isRegion}
				<div
					class="bg-background/85 pointer-events-none absolute bottom-4 left-4 z-10 w-56 rounded-lg border p-2.5 shadow-md backdrop-blur transition-opacity"
					class:opacity-50={switching}
				>
					<GraduatedLegend {scale} label={paintedLabel} />
				</div>
			{/if}
		</div>

		<aside class="bg-background w-[360px] shrink-0 space-y-4 overflow-y-auto border-l p-4">
			<!-- Compact ⌘K metric selector — one entry per metric (families collapse the
				 per-grain slugs); the grain selector below switches grain within it. -->
			<MetricCombobox
				items={familyItems}
				selectedSlug={currentFamily?.key ?? null}
				onSelect={(key) => selectFamily(key)}
			/>

			{#if currentFamily && currentFamily.options.length > 1}
				<div class="flex gap-0.5 rounded-md border p-0.5" role="group" aria-label="Spatial grain">
					{#each currentFamily.options as opt (opt.grain)}
						<button
							type="button"
							aria-pressed={selectedItem?.result_grain === opt.grain}
							class={`flex-1 rounded px-2 py-1 text-xs ${
								selectedItem?.result_grain === opt.grain
									? 'bg-accent text-accent-foreground'
									: 'text-muted-foreground hover:text-foreground'
							}`}
							onclick={() => selectGrain(opt.grain)}
						>
							{GRAIN_LABELS[opt.grain] ?? opt.grain}
						</button>
					{/each}
				</div>
			{/if}

			<div class="flex items-start justify-between gap-2">
				<div>
					<h2 class="text-sm font-semibold">{metricLabel}</h2>
					<p class="text-muted-foreground text-xs">{metricCaption}</p>
				</div>
			</div>

			{#if isRegion}
				<!-- Region grain: a single whole-city value as a KPI (no choropleth/chart). -->
				{#if regionLoadingState}
					<div
						role="status"
						aria-live="polite"
						class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
					>
						<div class="flex items-center gap-2">
							<Spinner class="text-primary size-4" aria-hidden="true" />
							<p class="text-sm font-medium">Loading the city value…</p>
						</div>
						<Skeleton class="mt-4 h-9 w-24" />
					</div>
				{:else}
					<div
						data-testid="region-kpi"
						class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
					>
						<p class="text-3xl font-semibold tabular-nums">{formatKpi(regionValue)}</p>
						<p class="text-muted-foreground mt-1 text-xs">{metricCaption}</p>
					</div>
				{/if}
				{#if selection.selectedResultSetId && !regionLoadingState}
					<ExportMenu projectId={projectStore.id} resultSetId={selection.selectedResultSetId} />
				{/if}
			{:else}
				{#if metricLoading}
					<div
						role="status"
						aria-live="polite"
						class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
					>
						<div class="flex items-center gap-2">
							<Spinner class="text-primary size-4" aria-hidden="true" />
							<div>
								<p class="text-sm font-medium">Loading</p>
								<p class="text-muted-foreground text-xs">
									Preparing the map, summary and distribution.
								</p>
							</div>
						</div>
						<div class="mt-4 space-y-2">
							<Skeleton class="h-7 w-28" />
							<div class="grid grid-cols-4 gap-2">
								<Skeleton class="h-10" />
								<Skeleton class="h-10" />
								<Skeleton class="h-10" />
								<Skeleton class="h-10" />
							</div>
						</div>
					</div>
					<section class="space-y-1.5">
						<div class="flex items-center justify-between">
							<h3 class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
								Distribution
							</h3>
						</div>
						<div class="rounded-lg border p-3">
							<div class="flex h-32 items-end gap-1">
								<Skeleton class="h-16 flex-1 rounded-sm" />
								<Skeleton class="h-24 flex-1 rounded-sm" />
								<Skeleton class="h-20 flex-1 rounded-sm" />
								<Skeleton class="h-12 flex-1 rounded-sm" />
								<Skeleton class="h-8 flex-1 rounded-sm" />
								<Skeleton class="h-5 flex-1 rounded-sm" />
							</div>
						</div>
					</section>
				{:else}
					<BenchmarkCard label={metricLabel} caption={metricCaption} unit={metricUnit} {values} />
				{/if}

				{#if selectedItem && selection.selectedResultSetId && !metricLoading}
					<ExportMenu projectId={projectStore.id} resultSetId={selection.selectedResultSetId} />
				{/if}

				{#if !metricLoading}
					<section class="space-y-1.5">
						<div class="flex items-center justify-between gap-2">
							<h3 class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
								Distribution
							</h3>
							<div class="flex items-center gap-1">
								<div class="flex gap-0.5 rounded-md border p-0.5">
									{#each CHART_KINDS as opt (opt.k)}
										<button
											type="button"
											aria-pressed={chartKind === opt.k}
											class={`rounded px-1.5 py-0.5 text-[10px] ${
												chartKind === opt.k
													? 'bg-accent text-accent-foreground'
													: 'text-muted-foreground hover:text-foreground'
											}`}
											onclick={() => selection.setChartKind(opt.k)}
										>
											{opt.label}
										</button>
									{/each}
								</div>
								<div class="flex gap-0.5 rounded-md border p-0.5">
									{#each AXIS_SCALES as opt (opt.k)}
										<button
											type="button"
											aria-pressed={axisScale === opt.k}
											class={`rounded px-1.5 py-0.5 text-[10px] ${
												axisScale === opt.k
													? 'bg-accent text-accent-foreground'
													: 'text-muted-foreground hover:text-foreground'
											}`}
											onclick={() => selection.setAxisScale(opt.k)}
										>
											{opt.label}
										</button>
									{/each}
								</div>
								<input
									type="number"
									min="8"
									max="80"
									step="1"
									value={binCount}
									aria-label="Distribution classes"
									class="border-input bg-input/30 h-6 w-12 rounded border px-1 text-right text-[10px] tabular-nums"
									onchange={(e) =>
										selection.setBinCount(Number((e.currentTarget as HTMLInputElement).value))}
								/>
							</div>
						</div>
						<DistributionChart
							{values}
							{scale}
							{selection}
							kind={chartKind}
							bins={binCount}
							{axisScale}
						/>
					</section>
				{/if}
			{/if}
		</aside>
	</div>
{/snippet}
