<script lang="ts">
	// Analysis: the map, full height, with the indicator list in a fixed side
	// panel (Downloads and the user's areas drill in at its foot), the layers in
	// the map's control group and a minimal legend. The run's state is the top
	// bar's chip, fed by this page's controller while it is mounted; on a phone a
	// pill over the map carries it. The run log covers the workspace at
	// `?panel=workflow`.
	//
	// Shows COMPUTED INDICATORS only (no raw-count fallback): the first renderable
	// indicator is auto-selected and painted from its value raster (ADR 0027),
	// classed by a scale computed client-side from its value summary.
	// With nothing computed yet, the page prompts to compute indicators.
	//
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		ArrowLeft,
		ChevronDown,
		Clock,
		Download,
		Layers,
		Shapes,
		TriangleAlert
	} from '@lucide/svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { createAnalysisWorkflowController } from '#lib/analysis/workflowController.svelte.js';
	import { createAnalysisResultsController } from '#lib/analysis/resultsController.svelte.js';
	import { createAnalysisLayersController } from '#lib/analysis/layersController.svelte.js';
	import AreasPanel from '#lib/components/analysis/panels/AreasPanel.svelte';
	import GroupedDownloads from '#lib/components/analysis/panels/GroupedDownloads.svelte';
	import IndicatorsPanel from '#lib/components/analysis/panels/IndicatorsPanel.svelte';
	import GroupedLayers from '#lib/components/layers/GroupedLayers.svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import RunLog from '#lib/components/workflow/RunLog.svelte';
	import RunStatusChip from '#lib/components/workflow/RunStatusChip.svelte';
	import { indicatorMarks } from '#lib/analysis/indicatorMarks.js';
	import { surfaceOpacity } from '#lib/analysis/surfaceOpacity.svelte.js';
	import { workflowRunDetailQuery } from '#lib/api/workflow.js';
	import { runStatusSource } from '#lib/workflow/runStatusSource.svelte.js';
	import AccessExplore from '#lib/components/analysis/AccessExplore.svelte';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import RunFailure from '#lib/components/analysis/RunFailure.svelte';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import ResultsMap from '#lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '#lib/onboarding/tourAnchors.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { areaSummaryQuery } from '#lib/api/areaSummary.js';
	import { citySummaryQuery } from '#lib/api/citySummary.js';
	import { projectWorkspaceQuery } from '#lib/api/workspace.js';
	import { catalogMetricsQuery } from '#lib/api/metrics.js';
	import {
		areaCsv,
		areaMeasures,
		areaRows,
		areaScale,
		areaTally,
		type AreaFrame
	} from '#lib/components/analysis/areaModel.js';
	import { upcomingTopics } from '#lib/components/analysis/indicatorModel.js';
	import { paletteRamp } from '#lib/components/layers/palettes.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn, formatHeadline, WIDE_SCREEN } from '#lib/utils.js';

	const projectId = () => projectStore.id;
	const projectWorkspace = projectWorkspaceQuery(projectId);
	const results = createAnalysisResultsController(projectId, () => projectWorkspace.data);
	const layerState = createAnalysisLayersController(
		projectId,
		() => projectWorkspace.data?.prepared_layers,
		() => projectStore.config?.region ?? null
	);
	const workflow = createAnalysisWorkflowController({
		projectId,
		config: () => projectStore.config,
		resuming: () => projectStore.resuming,
		workspace: () => projectWorkspace.data,
		workspaceUnavailable: () => projectWorkspace.isError,
		navigation: {
			url: () => page.url,
			navigate: (url, options) => void goto(url, options)
		}
	});
	const analysisState = workflow.analysisState;
	// The top bar's chip reads this page's controller while it is mounted.
	$effect(() => {
		const source = workflow.source;
		runStatusSource.current = source;
		return () => {
			if (runStatusSource.current === source) runStatusSource.current = null;
		};
	});
	// Phone (< sm): the map takes the screen; the list and the run are behind a pill.
	const wide = new MediaQuery(WIDE_SCREEN, true);
	// The side panel shows the indicators, or one of its drill-ins.
	let sideView = $state<'indicators' | 'downloads' | 'areas'>('indicators');
	let pickerOpen = $state(false);

	const prepared = $derived(projectWorkspace.data?.prepared_layers);
	// `pipeline_running` is part of readiness, not just `has_data`: during a rebuild
	// the manifest still serves the PREVIOUS generation's layers (they are file- and
	// tile-backed), but every per-layer GeoJSON read 409s because a subprocess holds
	// the project DB. Without this the map would trade an empty surface for a wall of
	// failed requests.
	const ready = $derived(layerState.ready);

	// --- input layers -------------------------------------------------------
	// The workspace draws the pipeline's produced layers UNDER the indicator
	// surface, so an input can be overlaid on a result without changing page — the
	// rule ArcGIS Map Viewer follows, where analysis output joins the same Layers
	// pane as its inputs. Visibility is the page's own $state (the panel mutates it
	// by reference) and persists per project, exactly as Explore did.
	// With a `region` entry in the manifest, the Input layers checkbox is the ONE
	// control over the boundary — on by default (seeded above), and off means off.
	// The map's stand-in boundary is for a project that has no entry to toggle yet.

	// Short render aliases only. Selection, loading, atomic frame transitions and
	// classification are owned by the result controller above.
	const pickableMetrics = $derived(results.metrics);
	const frame = $derived(results.frame);
	const scale = $derived(results.scale);
	const switching = $derived(results.switching);
	const paintedLabel = $derived(results.paintedLabel);
	const paintedUnit = $derived(results.paintedUnit);
	// The single prop every panel receives. GETTERS, not a snapshot: each access
	// re-reads the `$derived` above, so panels stay reactive without this file
	// having to own or duplicate their state. Adding a field here is how a future
	// panel gets new data — no existing panel's signature changes.
	// What the indicator panel previews while a run computes: the catalog's
	// metrics whose grains are among this run's scheduled indicator steps. With
	// nothing published and no run computing (never run, setup incomplete) it
	// previews the whole catalog, greyed.
	const indicatorPhase = $derived(
		workflow.timeline.find((step) => step.key === 'indicator_computation')
	);
	const indicatorsRunning = $derived(indicatorPhase?.status === 'running');
	const upcomingCatalog = catalogMetricsQuery(
		() => indicatorsRunning || results.metrics.length === 0
	);
	const scheduledIndicators = $derived(
		new Set((indicatorPhase?.tasks ?? []).map((task) => task.key))
	);

	// --- the user's areas ---------------------------------------------------
	// One surface at a time: while a measure is chosen the areas are on the map and
	// the grid and its legend are off, so the grid's eye cannot bring it back under
	// them. Choosing a grid metric clears the measure.
	const resultSets = (items: { result_set_id: string }[] | undefined) =>
		(items ?? []).map((item) => item.result_set_id).join(',') || null;
	const areaVersion = $derived(resultSets(projectWorkspace.data?.area_indicators.items));
	const areaSummary = areaSummaryQuery(projectId, () => areaVersion);
	// The whole-city figures: the areas' city reference, and an access card's basis note.
	const citySummary = citySummaryQuery(projectId, () =>
		resultSets(projectWorkspace.data?.city_indicators.items)
	);
	const areaCatalog = catalogMetricsQuery(() => areaVersion !== null);
	const measures = $derived(
		areaMeasures(areaSummary.data, areaCatalog.data?.items ?? [], citySummary.data?.figures ?? [])
	);
	let areaSlug = $state<string | null>(null);
	$effect(() => {
		projectId();
		areaSlug = null;
	});
	// A project that reports by its areas opens on them, once per project: on
	// walkability when the areas have it, else on the first measure.
	// Repeats the walkability entry of the backend's AREA_MAPS (src/ghsci/indicators/builtins/custom_areas.py).
	const OPENING_MEASURE = 'area_pop_all_cities_walkability';
	let openedOnAreas = $state<string | null>(null);
	$effect(() => {
		const id = projectId();
		if (!id || openedOnAreas === id) return;
		if (!projectStore.config?.custom_areas?.report_by_areas) return;
		if (!areaSummary.data?.features.length || !measures.length) return;
		openedOnAreas = id;
		areaSlug = measures.some((item) => item.slug === OPENING_MEASURE)
			? OPENING_MEASURE
			: measures[0].slug;
		sideView = 'areas';
	});
	// --- an access card's Explore ---------------------------------------------
	// Its distance map is `grid_distance_<key>_m`; the threshold it explores
	// recolours that map where a pixel is one cell.
	const accessKey = $derived(
		/^grid_distance_(.+)_m$/.exec(results.paintedMetric?.paint.item.slug ?? '')?.[1] ?? null
	);
	const accessBasis = $derived(
		citySummary.data?.figures.find((f) => f.slug === results.paintedMetric?.regionSlug)
			?.basis_note ?? null
	);
	let accessThreshold = $state<number | null>(null);
	let thresholdApplied = $state(false);

	const areaMeasure = $derived(measures.find((item) => item.slug === areaSlug) ?? null);
	const rows = $derived(areaRows(areaSummary.data, areaMeasure?.slug ?? null));
	const areaFrame = $derived.by<AreaFrame | null>(() => {
		const summary = areaSummary.data;
		if (!summary || !areaMeasure) return null;
		const ramp = (classes: number) => paletteRamp(prefsStore.prefs.palette, classes);
		return { summary, measure: areaMeasure, scale: areaScale(rows, areaMeasure.unit, ramp) };
	});
	const areaReference = $derived(
		areaMeasure?.cityValue != null
			? msg.legend_city_reference({
					value: `${formatHeadline(areaMeasure.cityValue, areaMeasure.unitLabel)} ${areaMeasure.unitLabel}`
				})
			: null
	);

	const workspace: AnalysisWorkspace = {
		get projectId() {
			return projectStore.id;
		},
		get metrics() {
			return results.metrics;
		},
		get selectedFamilyKey() {
			return results.selectedFamilyKey;
		},
		get indicatorProgress() {
			const phase = indicatorPhase;
			if (phase?.status !== 'running' || !phase.stepsTotal) return null;
			const done = phase.stepsDone ?? 0;
			// Every step done: the set publishes now, while the phase still writes
			// the map's value rasters, and from then on it can be opened.
			if (done === phase.stepsTotal && results.metrics.length) return null;
			return { done, total: phase.stepsTotal };
		},
		get upcomingTopics() {
			return upcomingTopics(
				upcomingCatalog.data?.items ?? [],
				indicatorsRunning ? scheduledIndicators : null
			);
		},
		selectFamily(key) {
			areaSlug = null;
			// The phone's sheet closes once a pick lands.
			pickerOpen = false;
			results.selectFamily(key);
		},
		get areaMeasures() {
			return measures;
		},
		get areaMeasure() {
			return areaMeasure;
		},
		get areaRows() {
			return rows;
		},
		get areasOverlap() {
			return areaSummary.data?.file_overlaps ?? false;
		},
		get areasAddUp() {
			const summary = areaSummary.data;
			if (!summary?.features.length) return null;
			return {
				shortfall: summary.shortfall,
				areas: summary.areas_population,
				city: summary.region_population
			};
		},
		selectAreaMeasure(slug) {
			areaSlug = slug;
		},
		areaCsv: () => (areaSummary.data ? areaCsv(areaSummary.data) : ''),
		get layers() {
			return layerState.layers;
		},
		get surfaceAbove() {
			if (areaFrame) return areaFrame.measure.label;
			return frame && results.indicatorVisible ? paintedLabel : null;
		},
		get reports() {
			const reports = projectWorkspace.data?.reports;
			// The workflow state can lead the workspace by a poll.
			const making = workflow.timeline.some(
				(step) => step.key === 'report_generation' && step.status === 'running'
			);
			return {
				status: making ? 'updating' : (reports?.status ?? 'absent'),
				items: reports?.items ?? []
			};
		},
		updateReport: () => void workflow.rerunPhase('report_generation'),
		get runActive() {
			return workflow.running;
		},
		get pendingPhases() {
			return workflow.pendingPhases;
		}
	};

	// A run that computed indicators ends on them: they are what it was for. Due
	// from the moment the run queues them, so a phase over between two polls
	// (results reused from cache) still counts.
	const indicatorsDue = $derived(
		workflow.pendingPhases.includes('indicator_computation') ||
			(indicatorPhase?.status === 'running' &&
				(workspace.indicatorProgress !== null || !indicatorPhase.stepsTotal))
	);
	let due = false;
	$effect(() => {
		const now = indicatorsDue;
		if (due && !now) sideView = 'indicators';
		due = now;
	});

	// --- per-indicator state ------------------------------------------------
	// Out of date and failed, from server data; failed wins. Looking at an
	// earlier run in the log changes neither the list nor the legend. While a run
	// goes the list is plain: the run is about to change both.
	const marks = $derived(
		workflow.running
			? new Map<string, 'stale' | 'failed'>()
			: indicatorMarks(results.metrics, workflow.staleIndicators, workflow.failedIndicators)
	);
	// The old panelAvailability.download rule: something to download.
	const hasDownloads = $derived(
		workspace.metrics.length > 0 ||
			workspace.layers.length > 0 ||
			workspace.reports.items.length > 0
	);
	const selectedMark = $derived(
		results.selectedFamilyKey ? marks.get(results.selectedFamilyKey) : undefined
	);
	const selectedFailed = $derived(selectedMark === 'failed');

	// --- the run log ----------------------------------------------------------
	let pastRunId = $state<string | null>(null);
	const pastRun = workflowRunDetailQuery(
		() => pastRunId,
		() => !!pastRunId
	);
	$effect(() => {
		if (!workflow.inspectorOpen) pastRunId = null;
	});
	const logPhases = $derived(
		pastRunId && pastRun.data ? workflow.viewOfRun(pastRun.data) : workflow.timeline
	);
</script>

<svelte:head><title>GHSCI — Analysis</title></svelte:head>

<div class="relative flex h-full min-h-0 flex-col">
	<h1 class="sr-only">{msg.analysis_page_heading()}</h1>
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if projectWorkspace.isPending || analysisState.isPending}
		<LoadingState message="Loading results…" />
	{:else if projectWorkspace.isError && !projectWorkspace.data}
		<!-- Only when there is nothing to show. A poll that fails with results
			 already on screen keeps them: the chip says it is reconnecting. -->
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			Could not load results. Is the backend running?
		</div>
	{:else}
		<!-- The map is the SHELL, not a branch. Nothing — not a run, not a failure,
			 not an empty project — replaces it, because unmounting MapLibre resets the
			 camera, re-raises the reveal curtain and re-fits. Every run state, the
			 failures included, is the chip's to say. -->
		{@render resultsView()}
		{#if workflow.inspectorOpen}
			<RunLog
				phases={logPhases}
				history={workflow.history}
				currentRunId={workflow.lastRun?.id ?? null}
				selectedRunId={pastRunId}
				onSelectRun={(id) => (pastRunId = id)}
				summary={workflow.summary}
				onClose={workflow.closeInspector}
			>
				{#snippet failure()}
					{#if workflow.failedRunId && !pastRunId}
						<RunFailure
							projectId={projectStore.id}
							runId={workflow.failedRunId}
							fallbackError={null}
							onRebuild={workflow.rebuild}
							rebuilding={workflow.rebuilding}
							onCheckForUpdates={workflow.checkForSourceUpdates}
						/>
					{/if}
				{/snippet}
			</RunLog>
		{/if}
	{/if}
</div>

{#snippet sidePanel()}
	{#if sideView === 'indicators'}
		<div class="min-h-0 flex-1 overflow-y-auto p-3">
			<IndicatorsPanel {workspace} {marks} muted={!workflow.readiness.complete} />
		</div>
		<div class="border-t p-2">
			{#if workspace.areaRows.length}
				<button
					type="button"
					onclick={() => (sideView = 'areas')}
					class={cn(buttonVariants({ variant: 'ghost' }), 'w-full justify-start')}
				>
					<Shapes class="size-4" aria-hidden="true" />
					{msg.analysis_tool_areas()}
				</button>
			{/if}
			{#if hasDownloads}
				<button
					type="button"
					onclick={() => (sideView = 'downloads')}
					class={cn(buttonVariants({ variant: 'ghost' }), 'w-full justify-start')}
				>
					<Download class="size-4" aria-hidden="true" />
					{msg.downloads_label()}
				</button>
			{/if}
		</div>
	{:else}
		<div class="flex items-center gap-1 border-b px-2 py-1.5">
			<button
				type="button"
				onclick={() => (sideView = 'indicators')}
				class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'gap-1.5')}
			>
				<ArrowLeft class="size-4" aria-hidden="true" />
				{msg.indicator_list_label()}
			</button>
			<h2 class="ml-auto pr-2 text-sm font-medium">
				{sideView === 'areas' ? msg.analysis_tool_areas() : msg.downloads_label()}
			</h2>
		</div>
		<div class="flex min-h-0 flex-1 flex-col overflow-y-auto p-3">
			{#if sideView === 'areas'}
				<AreasPanel {workspace} />
			{:else}
				<GroupedDownloads {workspace} />
			{/if}
		</div>
	{/if}
{/snippet}

{#snippet layersControl()}
	{#if workspace.layers.length}
		<Popover.Root>
			<Popover.Trigger
				class={buttonVariants({ variant: 'ghost', size: 'icon-sm' })}
				aria-label={msg.analysis_tool_layers()}
				title={msg.analysis_tool_layers()}
				data-tour={TOUR_ANCHORS.layers}
			>
				<Layers />
			</Popover.Trigger>
			<Popover.Content
				side="right"
				align="center"
				sideOffset={8}
				class="flex max-h-[70vh] w-80 max-w-[calc(100vw-1.5rem)] flex-col p-3"
			>
				<GroupedLayers layers={workspace.layers} surfaceAbove={workspace.surfaceAbove} />
			</Popover.Content>
		</Popover.Root>
	{/if}
{/snippet}

{#snippet resultsView()}
	<div class="flex h-full min-h-0">
		{#if wide.current}
			<svelte:boundary onerror={(e) => console.error('analysis panel failed to render', e)}>
				<aside
					class="bg-card flex min-h-0 w-72 shrink-0 flex-col border-r"
					aria-label={msg.indicator_list_label()}
					data-tour={TOUR_ANCHORS.rail}
				>
					{@render sidePanel()}
				</aside>
				{#snippet failed(error, reset)}
					<RenderFailure title={msg.boundary_analysis_panel_failed()} {error} {reset} />
				{/snippet}
			</svelte:boundary>
		{/if}

		<div
			class="relative min-h-0 w-full min-w-0 flex-1"
			data-tour={TOUR_ANCHORS.map}
			{...{ [TOUR_RESULTS_ATTR]: pickableMetrics.length > 0 }}
		>
			{#if !wide.current}
				<!-- Phone: the run's dot (its summary sheet) and the painted indicator
					 (the list's sheet). The top bar hides its chip here, so this dot
					 holds the run's one live region. With no side panel and the sheet
					 closed, the indicator button stands in for the tour's panel steps. -->
				<div class="absolute top-3 right-14 left-3 z-20">
					<div class="bg-card flex h-11 w-full items-center rounded-xl border shadow-md">
						<div class="flex h-full shrink-0" data-tour={TOUR_ANCHORS.run}>
							<RunStatusChip
								source={workflow.source}
								variant="sheet"
								dotOnly
								class="h-full px-3.5"
							/>
						</div>
						<div class="flex h-full min-w-0 flex-1" data-tour={TOUR_ANCHORS.rail}>
							<button
								type="button"
								onclick={() => (pickerOpen = true)}
								data-tour={TOUR_ANCHORS.indicator}
								class="flex h-full min-w-0 flex-1 items-center gap-2.5 pr-3.5 text-left text-sm font-medium"
							>
								<span class="min-w-0 flex-1 truncate">
									{areaFrame?.measure.label || paintedLabel || msg.analysis_choose_indicator()}
								</span>
								<ChevronDown class="text-muted-foreground size-4" aria-hidden="true" />
							</button>
						</div>
					</div>
				</div>
				<Sheet.Root bind:open={pickerOpen}>
					<Sheet.Content>
						<Sheet.Title class="sr-only">{msg.indicator_list_label()}</Sheet.Title>
						<div class="flex h-[75vh] flex-col">
							{@render sidePanel()}
						</div>
					</Sheet.Content>
				</Sheet.Root>
			{/if}
			<!-- MapLibre's style/tile edge cases are throw-prone; a boundary keeps a
				 map failure local instead of blanking the SPA. reset() re-renders the
				 map from current state. -->
			<svelte:boundary onerror={(e) => console.error('results map failed to render', e)}>
				<ResultsMap
					projectId={projectStore.id}
					frame={results.paintFrame}
					staged={results.stagedFrame}
					onTilesReady={results.tilesReady}
					grain="grid_cell"
					metricLabel={paintedLabel}
					metricUnit={paintedUnit}
					pending={switching}
					regionBounds={layerState.regionBounds}
					regionLoading={layerState.regionBoundsLoading}
					regionFetchable={ready}
					regionFallback={!layerState.regionInManifest}
					regionFallbackGeometry={layerState.regionPreviewGeometry}
					visible={results.indicatorVisible && !areaFrame && !selectedFailed}
					areas={areaFrame}
					manifestLayers={layerState.activeLayers}
					manifestVersion={prepared?.generation ?? null}
					coverageGate={workflow.coverageGate}
					threshold={accessThreshold}
					onThresholdApplied={(applied) => (thresholdApplied = applied)}
					layerOpacity={surfaceOpacity.value}
					controls={layersControl}
				/>
				{#snippet failed(error, reset)}
					<RenderFailure title={msg.boundary_map_failed()} {error} {reset} />
				{/snippet}
			</svelte:boundary>

			<!-- Switching metric: plain <LoadingState>, the one waiting idiom
				 everywhere. Non-interactive: the previous frame stays painted. -->
			{#if switching}
				<div class="pointer-events-none absolute inset-0 z-10">
					<LoadingState message="Loading…" />
				</div>
			{/if}
			<!-- Why the map paints nothing for the chosen indicator, when it cannot yet:
				 its raster file is not written. Gone as soon as the file is. -->
			{#if results.paintFrame && !results.paintFrame.rasterUrl && !areaFrame && results.indicatorVisible && !switching}
				<p
					role="status"
					data-testid="map-blocked"
					class="bg-background/90 absolute top-4 left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm whitespace-nowrap shadow-md backdrop-blur max-sm:top-16"
				>
					<Clock class="text-muted-foreground size-4" aria-hidden="true" />
					{msg.map_not_yet()}
				</p>
			{/if}
			{#if results.failed && !areaFrame && results.indicatorVisible}
				<p
					role="alert"
					data-testid="map-failed"
					class="bg-background/90 absolute top-4 left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm whitespace-nowrap shadow-md backdrop-blur max-sm:top-16"
				>
					<TriangleAlert class="text-destructive size-4" aria-hidden="true" />
					{msg.map_failed()}
				</p>
			{/if}
			<!-- The legend: name, ⓘ, eye, opacity and the colour strip, folded; its
				 class table one click away. It stays when the surface is hidden: it is
				 how the surface comes back. -->
			{#if areaFrame}
				<!-- No colours to key when the areas overlap: the map draws outlines. -->
				{#if !areaFrame.summary.file_overlaps}
					<div
						data-testid="areas-legend"
						class="bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md"
					>
						<GraduatedLegend
							scale={areaFrame.scale}
							classes={areaTally(rows, areaFrame.scale)}
							label={areaFrame.measure.label}
							countLabel={msg.legend_column_areas()}
							reference={areaReference}
							collapsed
						/>
					</div>
				{/if}
			{:else if selectedFailed}
				<!-- The chosen indicator failed: said where its legend would be. The
					 way to the reason is the log; Run again is the chip's. -->
				<div
					data-testid="indicator-failed"
					class="bg-card text-card-foreground absolute bottom-4 left-4 z-10 flex w-60 items-start gap-2 rounded-lg border p-2.5 text-xs shadow-md"
				>
					<TriangleAlert class="text-destructive mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
					<span class="min-w-0 flex-1">
						<span class="block font-medium">{msg.indicator_failed_title()}</span>
						<button
							type="button"
							class="text-muted-foreground hover:text-foreground underline underline-offset-2"
							onclick={workflow.openInspector}
						>
							{msg.indicator_failed_log()}
						</button>
					</span>
				</div>
			{:else if frame}
				{@const painted = results.paintedMetric}
				<!-- Opaque, so its small text keeps its contrast over any map (WCAG 1.4.3). -->
				<div
					data-testid="results-legend"
					class="bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md transition-opacity"
					class:opacity-50={switching}
				>
					<GraduatedLegend
						{scale}
						classes={results.classes}
						counting={results.classesPending}
						label={paintedLabel}
						about={painted && {
							summary: painted.summary,
							detail: `${painted.paint.unitLabel} · ${painted.paint.grainLabel}`,
							basis: painted.paint.basisNote
						}}
						visible={results.indicatorVisible}
						threshold={thresholdApplied ? accessThreshold : null}
						opacity={surfaceOpacity.value}
						onOpacity={(value) => surfaceOpacity.set(value)}
						stale={selectedMark === 'stale'}
						collapsed
						onToggleVisible={() => results.setIndicatorVisible(!results.indicatorVisible)}
					/>
					{#if accessKey && projectStore.id}
						{#key accessKey}
							<AccessExplore
								projectId={projectStore.id}
								{accessKey}
								basisNote={accessBasis}
								{thresholdApplied}
								onThreshold={(t) => (accessThreshold = t)}
							/>
						{/key}
					{/if}
				</div>
			{/if}
		</div>
	</div>
{/snippet}
