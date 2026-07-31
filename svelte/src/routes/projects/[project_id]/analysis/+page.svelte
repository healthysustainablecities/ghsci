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
	import { analysisStateQuery, resultsCurrent, resultsExist } from '$lib/api/analysis';
	import { advanceProject } from '$lib/api/advanceProject';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Button } from '$lib/components/ui/button';
	import { Play } from '@lucide/svelte';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { activeRunProgress } from '$lib/api/activeRunProgress.svelte';
	import RunFailure from '$lib/components/analysis/RunFailure.svelte';
	import RunProgressSteps from '$lib/components/analysis/RunProgressSteps.svelte';
	import IndicatorList from '$lib/components/analysis/IndicatorList.svelte';
	import { runProgressQuery, RUN_TERMINAL } from '$lib/api/layers';
	import { liveFromSteps } from '$lib/api/runProgress';
	import { groupByMetricFamily } from '$lib/components/indicators/logical';
	import { api } from '$lib/api/client';
	import { queryKeys } from '$lib/api/queryKeys';
	import { useQueryClient } from '@tanstack/svelte-query';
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
	import BenchmarkCard from '$lib/components/results/BenchmarkCard.svelte';
	import DistributionChart from '$lib/components/results/DistributionChart.svelte';
	import ExportMenu from '$lib/components/results/ExportMenu.svelte';
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { Skeleton } from '$lib/components/ui/skeleton';
	import { Spinner } from '$lib/components/ui/spinner';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';
	import LayerPanel from '$lib/components/explore/LayerPanel.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';

	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	// The workspace owns the run: one primary action, named for the analysis and
	// labelled from the single verdict, wherever you are inside it.
	$effect(() => {
		topbar.set(pageActions);
		return () => topbar.clear();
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

	// Anything to paint — INCLUDING a previous run's output under changed settings.
	// This route used to redirect to /indicators the moment the verdict went
	// non-current, so editing one parameter looked like the results had been
	// deleted. They had not: they are still stored, still valid for the settings
	// that produced them, and are exactly what the user wants to compare against.
	// So they stay on screen, marked, and the empty state is reserved for a
	// project that genuinely never produced any.
	const viewable = $derived(resultsExist(listing.data?.items ?? [], analysis));
	const outOfDate = $derived(viewable && !resultsCurrent(analysis));
	const computedAt = $derived(analysis?.results.completed_at ?? null);

	// Name what changed rather than saying "settings changed", which tells the user
	// nothing they can act on. The specific codes win; the generic one is the
	// fallback when the backend could not diff the previous snapshot.
	const REASON_WORDS: Record<string, string> = {
		region_changed: 'region',
		population_source_changed: 'population source',
		indicator_settings_changed: 'indicator settings'
	};
	const changedWhat = $derived(
		(analysis?.results.reason_codes ?? [])
			.map((c) => REASON_WORDS[c])
			.filter((w): w is string => !!w)
	);
	const staleDetail = $derived(
		[
			computedAt
				? `Computed ${new Date(computedAt).toLocaleDateString(undefined, {
						day: 'numeric',
						month: 'long'
					})}.`
				: null,
			changedWhat.length
				? `Project ${changedWhat.join(' and ')} changed since.`
				: 'Project settings changed since.'
		]
			.filter(Boolean)
			.join(' ')
	);

	// --- input layers -------------------------------------------------------
	// The workspace draws the pipeline's produced layers UNDER the indicator
	// surface, so an input can be overlaid on a result without changing page — the
	// rule ArcGIS Map Viewer follows, where analysis output joins the same Layers
	// pane as its inputs. Visibility is the page's own $state (the panel mutates it
	// by reference) and persists per project, exactly as Explore did.
	let layers = $state<VisibleLayer[]>([]);
	let seededKey: string | null = null;
	$effect(() => {
		const entries = m?.layers ?? [];
		const key = `${projectStore.id}:${m?.version ?? ''}`;
		if (!entries.length || key === seededKey) return;
		seededKey = key;
		const saved = loadLayerVisibility(projectStore.id);
		// Results read first: inputs default OFF here (unlike Explore, whose whole
		// subject is the inputs), with the region on as the framing reference.
		layers = entries.map((l) => ({
			...l,
			visible: saved[l.type_slug] ?? l.type_slug === 'region'
		}));
	});
	$effect(() => {
		if (layers.length) {
			saveLayerVisibility(
				projectStore.id,
				Object.fromEntries(layers.map((l) => [l.type_slug, l.visible]))
			);
		}
	});
	const activeLayers = $derived(layers.filter((l) => l.visible));

	// One label table, shared with every other run affordance in the app.
	const runLabel = $derived(
		analysis?.overall_status === 'failed'
			? 'Run again'
			: analysis?.overall_status === 'stale'
				? 'Update analysis'
				: analysis?.overall_status === 'current'
					? 'Re-run analysis'
					: 'Run analysis'
	);
	const runProg = activeRunProgress(() => listing.data?.items ?? []);
	const running = $derived(runProg.running || analysis?.overall_status === 'running');
	const qc = useQueryClient();

	// --- run progress + failure, absorbed from the Explore page ----------------
	// Follow whichever run is in flight — ours via the global tracker, or one the
	// manifest reports (started elsewhere, or before this page mounted).
	const followedRunId = $derived(
		activeRun.runId ?? (running ? (m?.last_run?.run_id ?? null) : null)
	);
	const progress = runProgressQuery(() => followedRunId);
	const progressStatus = $derived(progress.data?.status ?? null);
	const progressTerminal = $derived(!!progressStatus && RUN_TERMINAL.has(progressStatus));
	const steps = $derived(progress.data?.steps ?? []);
	const currentStep = $derived(progress.data?.currentStep ?? null);
	const live = $derived(running ? liveFromSteps(progress.data?.steps) : null);
	const phaseLabel = $derived(
		runProg.kind === 'indicator_only' || runProg.kind === 'report_only'
			? 'Computing indicators'
			: 'Building input layers'
	);
	// A failed run explains itself here rather than on a page the user has to find.
	const failedRunId = $derived(
		analysis?.overall_status === 'failed' ? (m?.last_run?.run_id ?? null) : null
	);
	let rebuilding = $state(false);
	async function rebuildProjectData() {
		if (!projectStore.id) return;
		rebuilding = true;
		try {
			await api.POST('/api/v1/projects/{project_id}/reset', {
				params: { path: { project_id: projectStore.id } }
			});
			await qc.invalidateQueries({ queryKey: queryKeys.layersAll() });
			await updateAnalysis();
		} finally {
			rebuilding = false;
		}
	}

	// The catalog, absorbed from the Indicators page: one row per metric with its
	// real computed status (never blanked when stale — see resultsExist).
	const catalogGroups = $derived(
		groupByMetricFamily(metricsQuery.data?.items ?? [], listing.data?.items ?? [])
	);

	// Refresh everything a finished run touched, once, when it lands.
	let notified: string | null = null;
	$effect(() => {
		if (progressTerminal && notified !== followedRunId) {
			notified = followedRunId;
			qc.invalidateQueries({ queryKey: queryKeys.layers(projectStore.id) });
			qc.invalidateQueries({ queryKey: queryKeys.layerGeojsonForProject(projectStore.id) });
		}
	});

	let updating = $state(false);
	async function updateAnalysis() {
		if (updating) return;
		updating = true;
		try {
			await advanceProject(projectStore.id, projectStore.config, analysis);
		} finally {
			updating = false;
		}
	}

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
	type VisibleLayer = LayerManifestEntry & { visible: boolean };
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

	// selection.selectedSlug is a REAL indicator slug; the active family is the one
	// whose grains include it (drives the picker label + grain selector).
	const currentFamily = $derived<RenderableFamily | null>(
		renderableFamilies.find((f) => f.options.some((o) => o.item.slug === selection.selectedSlug)) ??
			null
	);
	const selectedItem = $derived(
		selection.selectedSlug ? (itemBySlug.get(selection.selectedSlug) ?? null) : null
	);
	// Auto-select the first metric in the RAIL's display order — the list the user
	// actually sees is the one source of ordering now, so the auto-selection and the
	// first visible row can't disagree. Only families the map can paint are eligible.
	const firstFamilyKey = $derived(
		catalogGroups.flatMap((g) => g.metrics).find((m) => familyByKey.has(m.key))?.key ?? null
	);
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

<svelte:head><title>GHSCI — Analysis</title></svelte:head>

{#snippet pageActions()}
	{#if running}
		<RunIndicator label={activeRun.label} done={runProg.count} total={runProg.total} />
	{:else}
		<span data-tour="analysis-run" class="contents">
			<Button class="gap-2" onclick={updateAnalysis} disabled={updating}>
				<Play class="size-4" />
				{runLabel}
			</Button>
		</span>
	{/if}
{/snippet}

<div class="relative h-full" data-tour="analysis-map">
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if manifest.isPending || listing.isPending || analysisState.isPending}
		<LoadingState message="Loading results…" />
	{:else if manifest.isError}
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			Could not load results. Is the backend running?
		</div>
	{:else if running && !viewable}
		<!-- A run owns the surface ONLY when there is nothing else to show. With prior
			 results on disk they stay painted (the whole point of Phase 2 — a run does
			 not delete what came before it), and progress rides in the top-bar badge.
			 The per-step checklist is what makes a multi-minute FIRST run watchable. -->
		<div class="flex h-full items-center justify-center overflow-y-auto">
			<RunProgressSteps
				{steps}
				{phaseLabel}
				{currentStep}
				done={runProg.count}
				total={runProg.total}
			/>
		</div>
	{:else if failedRunId && !viewable}
		<!-- Likewise the failure explanation: one title, one action, details on
			 disclosure. Absorbed from Explore rather than lost with it. -->
		<div class="flex h-full items-center justify-center overflow-y-auto">
			<RunFailure
				projectId={projectStore.id}
				runId={failedRunId}
				fallbackError={m?.last_run?.error ?? null}
				onRetry={updateAnalysis}
				onRebuild={rebuildProjectData}
				{rebuilding}
			/>
		</div>
	{:else if viewable}
		{@render resultsView()}
	{:else}
		<!-- Reserved for a project that has genuinely never produced results. Out of
			 date is NOT this state — those results render above, marked. -->
		<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
			<p class="text-foreground text-sm font-medium">No results yet</p>
			<p class="text-muted-foreground max-w-md text-xs">
				Run the analysis to compute indicators for this project.
			</p>
			<Button onclick={updateAnalysis} disabled={updating}>Run analysis</Button>
		</div>
	{/if}
</div>

{#snippet resultsView()}
	<!-- Hybrid layout: linked map on the left, results panel on the right. -->
	<div class="flex h-full flex-col">
		{#if outOfDate}
			<!-- Persistent, not a toast: a toast disappears, and this is a standing
				 property of what is on screen for as long as it is on screen. -->
			<div class="px-4 pt-3">
				<InlineMessage
					variant="warning"
					title="These results are out of date"
					description={staleDetail}
					actionLabel="Update analysis"
					onAction={updateAnalysis}
					actionDisabled={updating}
					data-testid="results-stale-banner"
				/>
			</div>
		{/if}
		<div class="flex min-h-0 flex-1">
			<!-- Left rail: what to look at. The indicator picker and the layer list are
				 the same question ("which surface am I reading?") answered at two
				 grains, so they sit together rather than on two separate pages. -->
			<!-- ONE rail. It previously held a metric picker AND a full catalog — the
				 same information twice — and the catalog was a full-page component, so
				 the rail grew to ~1000px and left the map ZERO width. The list is the
				 selector; layers collapse; the map is the dominant surface. -->
			<!-- ONE rail. It previously held a metric picker AND a full catalog — the
				 same information twice — and the catalog was a full-page component, so
				 the rail grew past 1000px and left the map ZERO width.
				 Layers are PINNED to the bottom rather than stacked under the indicator
				 list: with ~30 metrics they were only reachable by scrolling the whole
				 list, so a layer toggle cost a scroll hunt. The list scrolls in its own
				 box; the layer disclosure stays put. -->
			<!-- ONE rail, three collapsible sections. The workspace used to bracket the
				 map with a rail on each side, which cost ~640px of a 1440px window and
				 left the map barely more than half the screen. Everything about the
				 analysis now lives on the left — pick an indicator, read its numbers,
				 toggle the layers it was computed from — and the map takes the rest.
				 Each section caps its own height and scrolls internally, so all three
				 headers stay reachable no matter how long the catalog is. -->
			<aside
				class="bg-background flex w-80 min-w-0 shrink-0 flex-col overflow-y-auto border-r"
				aria-label="Analysis panel"
				data-tour="analysis-rail"
			>
				<details open class="min-w-0 border-b">
					<summary
						class="text-muted-foreground hover:text-foreground cursor-pointer px-4 py-2.5 text-[11px] font-semibold tracking-wide uppercase select-none"
					>
						Indicator catalog
					</summary>
					<div class="max-h-[34vh] overflow-y-auto px-3 pb-3">
						<IndicatorList
							groups={catalogGroups}
							selectedKey={currentFamily?.key ?? null}
							{live}
							onSelect={(key) => selectFamily(key)}
						/>
					</div>
				</details>

				<details open class="min-w-0 border-b">
					<summary
						class="text-muted-foreground hover:text-foreground cursor-pointer px-4 py-2.5 text-[11px] font-semibold tracking-wide uppercase select-none"
					>
						Summary statistics
					</summary>
					<div class="max-h-[34vh] min-w-0 space-y-3 overflow-y-auto px-3 pb-3">
						{#if currentFamily && currentFamily.options.length > 1}
							<div
								class="flex gap-0.5 rounded-md border p-0.5"
								role="group"
								aria-label="Spatial grain"
							>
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
								<h2 data-testid="metric-readout-title" class="text-sm font-semibold">
									{metricLabel}
								</h2>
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
								<ExportMenu
									projectId={projectStore.id}
									resultSetId={selection.selectedResultSetId}
								/>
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
										<h3
											class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase"
										>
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
								<BenchmarkCard
									label={metricLabel}
									caption={metricCaption}
									unit={metricUnit}
									{values}
								/>
							{/if}

							{#if selectedItem && selection.selectedResultSetId && !metricLoading}
								<ExportMenu
									projectId={projectStore.id}
									resultSetId={selection.selectedResultSetId}
								/>
							{/if}

							{#if !metricLoading}
								<!-- The chart stays visible — it is the map's brush filter, not decoration
								 — but its four controls (bars/violin, lin/log, bin count) were a row of
								 chrome above a small chart, permanently. They move behind a disclosure;
								 the defaults are what almost every reading uses. -->
								<section class="space-y-1.5">
									<div class="flex items-center justify-between gap-2">
										<h3
											class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase"
										>
											Distribution
										</h3>
										<details class="group relative">
											<summary
												class="text-muted-foreground hover:text-foreground cursor-pointer list-none text-[11px] select-none"
												aria-label="Distribution options"
											>
												Options
											</summary>
											<div
												class="bg-popover absolute right-0 z-20 mt-1 flex items-center gap-1 rounded-md border p-1 shadow-md"
											>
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
													size="1"
													value={binCount}
													aria-label="Distribution classes"
													class="border-input bg-input/30 h-6 w-12 min-w-0 rounded border px-1 text-right text-[10px] tabular-nums"
													onchange={(e) =>
														selection.setBinCount(
															Number((e.currentTarget as HTMLInputElement).value)
														)}
												/>
											</div>
										</details>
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
					</div>
				</details>

				{#if layers.length}
					<details class="min-w-0">
						<summary
							class="text-muted-foreground hover:text-foreground cursor-pointer px-4 py-2.5 text-[11px] font-semibold tracking-wide uppercase select-none"
						>
							Map layers
						</summary>
						<div class="max-h-64 overflow-y-auto px-3 pb-3">
							<LayerPanel {layers} floating={false} />
						</div>
					</details>
				{/if}
			</aside>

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
					manifestLayers={activeLayers}
					manifestVersion={m?.version ?? null}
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
		</div>
	</div>
{/snippet}
