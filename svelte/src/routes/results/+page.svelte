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
	// Building data is owned by Explore (this page never triggers an apply).
	import { goto } from '$app/navigation';
	import { projectStore } from '$lib/stores/project.svelte';
	import { layersManifestQuery, regionBboxQuery, layerGeojsonQuery } from '$lib/api/layers';
	import { projectIndicatorsQuery, isRenderableResultItem } from '$lib/api/indicators';
	import { resultValuesQuery } from '$lib/api/results';
	import { choroplethScaleFromValues } from '$lib/components/explore/paint';
	import { paletteRamp } from '$lib/components/explore/palettes';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Switch } from '$lib/components/ui/switch';
	import { Map as MapIcon, Calculator } from '@lucide/svelte';
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import DistributionChart from '$lib/components/results/DistributionChart.svelte';
	import GraduatedLegend from '$lib/components/explore/GraduatedLegend.svelte';
	import BenchmarkCard from '$lib/components/results/BenchmarkCard.svelte';
	import MetricCombobox from '$lib/components/results/MetricCombobox.svelte';
	import ParityCompare from '$lib/components/results/ParityCompare.svelte';
	import ExportMenu from '$lib/components/results/ExportMenu.svelte';

	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	// No top-bar action on this page — clear any left by the previous route.
	$effect(() => {
		topbar.clear();
	});

	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const region = regionBboxQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);

	const m = $derived(manifest.data);
	const dataState = $derived(m?.data_state ?? null);
	const gridLayer = $derived(
		m?.layers.find((l) => l.type_slug === 'grid_cell' && l.choropleth) ?? null
	);
	const ready = $derived(!!m?.has_data && !!gridLayer);
	const building = $derived(!!m?.pipeline_running);
	// An indicator/report run holds the project DB: result values 409 until it
	// finishes, so show a "computing" notice rather than a half-loaded view.
	const computeRunning = $derived(!!m?.compute_running);

	// The map↔chart link + metric selection. Reset when the open project changes.
	const selection = new ResultsSelection();
	let lastPid: string | null = null;
	$effect(() => {
		const id = projectStore.id;
		if (id !== lastPid) {
			lastPid = id;
			selection.clear();
		}
	});

	// Renderable in the picker: computed, numeric, per-feature (map-able) indicators.
	// Region-grain (city means) are scorecards, handled in a later slice.
	const renderableItems = $derived((listing.data?.items ?? []).filter(isRenderableResultItem));
	const selectedItem = $derived(
		selection.selectedSlug
			? (renderableItems.find((it) => it.slug === selection.selectedSlug) ?? null)
			: null
	);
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
		const first = renderableItems[0];
		if (first && first.slug !== selection.selectedSlug) {
			selection.selectMetric(first.slug, first.result_set_id ?? null);
		}
	});
	// The geometry layer to paint: the selected indicator's grain, else grid_cell.
	const grain = $derived<'grid_cell' | 'sample_point'>(
		selectedItem?.result_grain === 'sample_point' ? 'sample_point' : 'grid_cell'
	);

	// The selected (modern) metric's computed legacy-v0 twin, if any → parity compare.
	const legacyTwin = $derived.by(() => {
		const it = selectedItem;
		if (!it || it.is_legacy || !it.variant_slug) return null;
		const twin = (listing.data?.items ?? []).find((t) => t.slug === it.variant_slug);
		return twin && twin.computed && twin.result_set_id ? twin : null;
	});
	const canCompare = $derived(!!legacyTwin);
	const compareOn = $derived(selection.compareLegacy && canCompare);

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
		() => ready
	);
	const valuesQuery = resultValuesQuery(projectId, () => selection.selectedResultSetId);
	// The legacy twin's values (only fetched while comparing).
	const legacyValuesQuery = resultValuesQuery(projectId, () =>
		compareOn ? (legacyTwin?.result_set_id ?? null) : null
	);
	const legacyValues = $derived.by<number[]>(() => {
		const vals = legacyValuesQuery.data?.values ?? {};
		return Object.values(vals).filter(
			(v): v is number => typeof v === 'number' && Number.isFinite(v)
		);
	});
	const valuesReady = $derived(
		!selectedItem ||
			(!!selection.selectedResultSetId &&
				valuesQuery.data?.result_set_id === selection.selectedResultSetId)
	);
	const geometryReady = $derived(!!geomGeojson.data && !geomGeojson.isPending);
	const metricLoading = $derived(!!selectedItem && (!valuesReady || !geometryReady));

	// feature_id → value for the selected indicator (the join key the map uses).
	const valueById = $derived.by<Record<string, number>>(() => {
		const out: Record<string, number> = {};
		if (!selectedItem || valuesQuery.data?.result_set_id !== selection.selectedResultSetId) {
			return out;
		}
		const vals = valuesQuery.data?.values ?? {};
		for (const [fid, v] of Object.entries(vals)) {
			if (typeof v === 'number' && Number.isFinite(v)) out[fid] = v;
		}
		return out;
	});
	const values = $derived(Object.values(valueById));

	// One scale shared by map + legend + chart: client quantile breaks over the
	// selected indicator's values.
	const scale = $derived(
		choroplethScaleFromValues(values, undefined, paletteRamp(prefsStore.prefs.palette))
	);

	const metricLabel = $derived(selectedItem?.name ?? '');
	const metricUnit = $derived(selectedItem?.unit ?? '');
	const metricCaption = $derived(
		selectedItem
			? `per ${grain.replace('_', ' ')}${selectedItem.unit ? ` · ${selectedItem.unit}` : ''}`
			: ''
	);
</script>

<svelte:head><title>GHSCI — Results</title></svelte:head>

<div class="relative h-full">
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if manifest.isPending}
		<div class="text-muted-foreground flex h-full items-center justify-center text-sm">
			Loading results…
		</div>
	{:else if manifest.isError}
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			Could not load results. Is the backend running?
		</div>
	{:else if building}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<span
				class="text-muted-foreground h-6 w-6 animate-spin rounded-full border-2 border-current border-t-transparent"
			></span>
			<p class="text-foreground text-sm font-medium">Building the project data…</p>
			<p class="text-muted-foreground text-xs">This view updates automatically when it finishes.</p>
		</div>
	{:else if !ready}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-muted-foreground max-w-md text-sm">
				{#if dataState === 'failed'}
					The last data build failed. Open Explore to see why and rebuild.
				{:else}
					No data has been built for this project yet. Open Explore to build the map layers, then
					come back to explore the results.
				{/if}
			</p>
			<Button href="/explore" variant="default" class="gap-2">
				<MapIcon class="size-4" /> Open Explore
			</Button>
		</div>
	{:else if listing.isPending}
		<div class="text-muted-foreground flex h-full items-center justify-center text-sm">
			Loading indicators…
		</div>
	{:else if renderableItems.length === 0}
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			{#if computeRunning}
				<!-- A compute is in flight (the top-bar badge shows live progress); the
					 first results will land here automatically — no duplicate spinner. -->
				<p class="text-muted-foreground max-w-md text-sm">
					Your indicators are computing — results will appear here automatically when they finish.
				</p>
			{:else}
				<p class="text-muted-foreground max-w-md text-sm">
					No indicators have been computed yet. Run
					<span class="text-foreground font-medium">Compute indicators</span> to explore density, accessibility
					and walkability here.
				</p>
				<Button href="/indicators" variant="default" class="gap-2">
					<Calculator class="size-4" /> Compute indicators
				</Button>
			{/if}
		</div>
	{:else}
		<!-- Hybrid layout: linked map on the left, results panel on the right. -->
		<div class="flex h-full">
			<div class="relative min-w-0 flex-1">
				<ResultsMap
					projectId={projectStore.id}
					geojson={geomGeojson.data}
					{valueById}
					{scale}
					{grain}
					filterToValues={!!selectedItem && !metricLoading}
					{metricLabel}
					{metricUnit}
					bbox={region.data ?? null}
					{selection}
				/>
				{#if metricLoading}
					<div
						class="pointer-events-none absolute inset-0 z-20 flex items-center justify-center bg-background/10 backdrop-blur-[1px]"
					>
						<div
							role="status"
							aria-live="polite"
							class="bg-background/90 text-foreground w-64 rounded-lg border p-3 shadow-lg backdrop-blur"
						>
							<div class="flex items-center gap-2">
								<span
									class="text-primary h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"
								></span>
								<div>
									<p class="text-xs font-medium">Loading indicator</p>
									<p class="text-muted-foreground text-[10px]">
										Joining values to the result layer…
									</p>
								</div>
							</div>
							<div class="bg-muted mt-3 h-1 overflow-hidden rounded-full">
								<div class="bg-primary/70 h-full w-1/2 animate-pulse rounded-full"></div>
							</div>
						</div>
					</div>
				{/if}
				<!-- Floating legend over the map (Felt/Kepler style); non-interactive
						 so it never steals map drags. Frees the panel's vertical space. -->
				<div
					class="bg-background/85 pointer-events-none absolute bottom-4 left-4 z-10 w-56 rounded-lg border p-2.5 shadow-md backdrop-blur"
				>
					<GraduatedLegend {scale} label={metricLabel} />
				</div>
			</div>

			<aside class="bg-background w-[360px] shrink-0 space-y-4 overflow-y-auto border-l p-4">
				{#if computeRunning}
					<!-- A recompute is in flight: the values below are the LAST results until
						 it finishes (the top-bar badge shows live progress). Flag it so the
						 numbers aren't read as already-current. -->
					<div
						role="status"
						class="border-primary/30 bg-primary/5 text-muted-foreground flex items-center gap-2 rounded-md border px-3 py-2 text-xs"
					>
						<span
							class="text-primary h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-current border-t-transparent"
						></span>
						Recomputing indicators — values update automatically when it finishes.
					</div>
				{/if}
				<!-- Compact ⌘K metric selector (replaces the always-expanded list). -->
				<MetricCombobox
					items={renderableItems}
					selectedSlug={selection.selectedSlug}
					onSelect={(slug, rsid) => selection.selectMetric(slug, rsid)}
				/>

				<div class="flex items-start justify-between gap-2">
					<div>
						<h2 class="text-sm font-semibold">{metricLabel}</h2>
						<p class="text-muted-foreground text-xs">{metricCaption}</p>
					</div>
					{#if canCompare}
						<label class="flex shrink-0 items-center gap-1.5 text-[11px]">
							<span class="text-muted-foreground">Legacy</span>
							<Switch
								checked={selection.compareLegacy}
								onCheckedChange={(v) => selection.setCompareLegacy(v)}
							/>
						</label>
					{/if}
				</div>

				{#if metricLoading}
					<div
						role="status"
						aria-live="polite"
						class="rounded-lg border bg-card p-4 text-card-foreground shadow-sm"
					>
						<div class="flex items-center gap-2">
							<span
								class="text-primary h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"
							></span>
							<div>
								<p class="text-sm font-medium">Loading indicator values</p>
								<p class="text-muted-foreground text-xs">
									Preparing the map, summary and distribution.
								</p>
							</div>
						</div>
						<div class="mt-4 space-y-2">
							<div class="bg-muted h-7 w-28 animate-pulse rounded"></div>
							<div class="grid grid-cols-4 gap-2">
								<div class="bg-muted h-10 animate-pulse rounded"></div>
								<div class="bg-muted h-10 animate-pulse rounded"></div>
								<div class="bg-muted h-10 animate-pulse rounded"></div>
								<div class="bg-muted h-10 animate-pulse rounded"></div>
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
								<div class="bg-muted h-16 flex-1 animate-pulse rounded-sm"></div>
								<div class="bg-muted h-24 flex-1 animate-pulse rounded-sm"></div>
								<div class="bg-muted h-20 flex-1 animate-pulse rounded-sm"></div>
								<div class="bg-muted h-12 flex-1 animate-pulse rounded-sm"></div>
								<div class="bg-muted h-8 flex-1 animate-pulse rounded-sm"></div>
								<div class="bg-muted h-5 flex-1 animate-pulse rounded-sm"></div>
							</div>
						</div>
					</section>
				{:else if compareOn}
					<ParityCompare modernValues={values} {legacyValues} unit={metricUnit} />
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
								{#if !compareOn}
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
								{/if}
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
							kind={compareOn ? 'hist' : chartKind}
							compareValues={compareOn ? legacyValues : []}
							bins={binCount}
							{axisScale}
						/>
						{#if compareOn}
							<p class="text-muted-foreground text-[10px]">
								<span class="text-[#dc2626]">▬</span> legacy v0 distribution
							</p>
						{/if}
					</section>
				{/if}
			</aside>
		</div>
	{/if}
</div>
