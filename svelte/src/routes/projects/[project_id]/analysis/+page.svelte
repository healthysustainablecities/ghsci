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
	import { ChevronDown, Clock, Layers, TriangleAlert } from '@lucide/svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { createAnalysisWorkflowController } from '#lib/analysis/workflowController.svelte.js';
	import { createAnalysisResultsController } from '#lib/analysis/resultsController.svelte.js';
	import { createAnalysisLayersController } from '#lib/analysis/layersController.svelte.js';
	// The side panel's views and the layer list load after the map: they carry the
	// search list, the style controls and the download list, none of which the
	// first paint needs.
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import RunLog from '#lib/components/workflow/RunLog.svelte';
	import RunStatusChip from '#lib/components/workflow/RunStatusChip.svelte';
	import { indicatorMarks } from '#lib/analysis/indicatorMarks.js';
	import { surfaceOpacity } from '#lib/analysis/surfaceOpacity.svelte.js';
	import { workflowRunDetailQuery } from '#lib/api/workflow.js';
	import { runStatusSource } from '#lib/workflow/runStatusSource.svelte.js';
	import { createAccessController } from '#lib/analysis/accessController.svelte.js';
	import { createAreasController } from '#lib/analysis/areasController.svelte.js';
	import AnalysisSidePanel, {
		type SideView
	} from '#lib/components/analysis/AnalysisSidePanel.svelte';
	import AccessDistanceControl from '#lib/components/analysis/AccessDistanceControl.svelte';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import RunFailure from '#lib/components/analysis/RunFailure.svelte';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import ResultsMap from '#lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '#lib/onboarding/tourAnchors.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { projectWorkspaceQuery, resultVersion } from '#lib/api/workspace.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { areaTally } from '#lib/components/analysis/areaModel.js';
	import { nextShown } from '#lib/components/layers/surfaces.js';
	import { upcomingTopics } from '#lib/components/analysis/indicatorModel.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { WIDE_SCREEN } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { refetchFailedReads } from '#lib/api/queryClient.js';
	import { rasterReady } from '#lib/async/rasterReady.svelte.js';

	const queryClient = useQueryClient();
	const projectId = () => projectStore.id;
	const projectWorkspace = projectWorkspaceQuery(projectId);
	const results = createAnalysisResultsController(
		projectId,
		() => projectWorkspace.data,
		() => page.url.searchParams.get('metric')
	);
	const layerState = createAnalysisLayersController(
		projectId,
		() => projectWorkspace.data?.prepared_layers,
		() => projectStore.config?.region ?? null
	);
	const workflow = createAnalysisWorkflowController({
		projectId,
		config: () => projectStore.config,
		resuming: () => projectStore.resuming,
		saved: () => projectStore.saved(),
		workspace: () => projectWorkspace.data,
		workspaceUnavailable: () => workspaceFailure.current !== null,
		navigation: {
			url: () => page.url,
			navigate: (url, options) => void goto(url, options)
		}
	});
	const analysisState = workflow.analysisState;
	const workspaceFailure = lastFailure(projectWorkspace);
	const analysisFailure = lastFailure(analysisState);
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
	let sideView = $state<SideView>('indicators');
	let pickerOpen = $state(false);
	let sidePanelElement = $state<HTMLElement>();
	// `?layer=` opens the page on an input layer, once: alone on the map, with the
	// list that holds its legend open where there is room for both.
	let layersOpen = $state(false);
	let openedLayer: string | null = null;
	$effect(() => {
		const id = page.url.searchParams.get('layer');
		const layer = id === openedLayer ? null : layerState.layers.find((one) => one.id === id);
		if (!layer) return;
		openedLayer = id;
		layer.visible = true;
		layer.shownAt = nextShown();
		results.setIndicatorVisible(false);
		layersOpen = wide.current;
	});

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
	const frame = $derived(results.frame);
	const scale = $derived(results.scale);
	const switching = $derived(results.switching);
	const paintedLabel = $derived(results.paintedLabel);
	const paintedUnit = $derived(results.paintedUnit);
	// What the indicator panel previews while a run computes: the catalog's
	// metrics whose grains are among this run's scheduled indicator steps. With
	// nothing published and no run computing (never run, setup incomplete) it
	// previews the whole catalog, greyed.
	const indicatorPhase = $derived(
		workflow.timeline.find((step) => step.key === 'indicator_computation')
	);
	const indicatorsRunning = $derived(indicatorPhase?.status === 'running');
	const upcomingCatalog = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: indicatorsRunning || results.metrics.length === 0
	}));
	const scheduledIndicators = $derived(
		new Set((indicatorPhase?.tasks ?? []).map((task) => task.key))
	);

	// --- the user's areas, and access at the reader's walking distance ----------
	// One surface at a time: while a measure is chosen the areas are on the map and
	// the grid and its legend are off, so the grid's eye cannot bring it back under
	// them. Choosing a grid metric clears the measure.
	const areas = createAreasController(
		() => ({
			projectId: projectId(),
			workspace: projectWorkspace.data,
			opens:
				!!projectStore.config?.custom_areas?.report_by_areas && !page.url.searchParams.has('layer'),
			// Read late: the two controllers read each other.
			get access() {
				return access;
			}
		}),
		() => (sideView = 'areas')
	);
	const areaFrame = $derived(areas.frame);
	/** The result on the map: the areas' or the grid's. An access one is read at the
	 *  distance the control holds. */
	const shownItem = $derived(areas.published ?? results.frame?.item ?? null);
	const access = createAccessController(() => ({
		projectId: projectId(),
		key: shownItem?.access_key ?? null,
		version: shownItem?.result_set_id ?? null,
		areas: areas.published !== null
	}));
	/** The threshold control is on the map: an access metric is painted. */
	const showAccessControl = $derived(
		access.answer !== null &&
			access.value !== null &&
			(!!areaFrame || (!!frame && !areas.published && results.indicatorVisible))
	);
	// The squares at the distance, painted like the published ones (only the address
	// changes). The next raster loads unseen and shows once its tiles are in.
	const publishedUrl = $derived(results.paintFrame?.rasterUrl ?? null);
	const wantedUrl = $derived(access.rasterUrl === undefined ? publishedUrl : access.rasterUrl);
	let held = $state<{ over: string | null; url: string | null } | null>(null);
	const shownUrl = $derived(held && held.over === publishedUrl ? held.url : publishedUrl);
	const nextUrl = $derived(wantedUrl === shownUrl ? null : wantedUrl);
	const next = rasterReady(() => nextUrl);
	$effect(() => {
		if (next.ready) held = { over: publishedUrl, url: wantedUrl };
	});
	const paintFrame = $derived(
		results.paintFrame && shownUrl !== publishedUrl
			? { ...results.paintFrame, rasterUrl: shownUrl }
			: results.paintFrame
	);
	const stagedFrame = $derived(
		results.stagedFrame ??
			(results.paintFrame && nextUrl ? { ...results.paintFrame, rasterUrl: nextUrl } : null)
	);
	const tilesReady = (url: string) => {
		next.tilesReady(url);
		results.tilesReady(url);
	};
	/** Nothing will paint for the chosen metric: its distribution, or the raster the map
	 *  is given, could not be read. */
	const paintedTileJson = useRasterTileJson(() => paintFrame?.rasterUrl ?? null);
	const mapFailed = $derived(results.failed || paintedTileJson.failed);

	// What the panels receive. GETTERS, not a snapshot: each access re-reads its
	// source, so panels stay reactive without this file duplicating their state.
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
			areas.select(null);
			// The phone's sheet closes once a pick lands.
			pickerOpen = false;
			results.selectFamily(key);
			// A pick is shown, whatever was hidden before it.
			results.setIndicatorVisible(true);
		},
		get layers() {
			return layerState.layers;
		},
		get resultAbove() {
			return !!areaFrame || (!!frame && results.indicatorVisible);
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
		// Not under a reader who is in the panel.
		if (due && !now && !sidePanelElement?.contains(document.activeElement)) sideView = 'indicators';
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
	const selectedMark = $derived(
		results.selectedFamilyKey ? marks.get(results.selectedFamilyKey) : undefined
	);
	const selectedFailed = $derived(selectedMark === 'failed');
	/** The painted metric's distribution is on the map, where the threshold control
	 *  goes: the server gives an access metric none, so they never meet. */
	const distribution = $derived(
		frame?.item.distribution && !areas.published && !selectedFailed && results.indicatorVisible
			? frame
			: null
	);
	/** Not read while a run replaces them: the reads are refused until it ends. */
	const cityVersion = $derived.by(() => {
		const city = projectWorkspace.data?.city_indicators;
		return city?.status === 'updating' ? null : resultVersion(city?.items);
	});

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

<svelte:head><title>{msg.analysis_page_title()}</title></svelte:head>

<div class="relative flex h-full min-h-0 flex-col">
	<h1 class="sr-only">{msg.analysis_page_heading()}</h1>
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if (projectWorkspace.isPending && !workspaceFailure.current) || (analysisState.isPending && !analysisFailure.current)}
		<LoadingState message={msg.analysis_loading()} />
	{:else if !projectWorkspace.data}
		<!-- Only when there is nothing to show. A poll that fails with results
			 already on screen keeps them: the chip says it is reconnecting. -->
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			{msg.analysis_load_failed()}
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
	<AnalysisSidePanel
		bind:view={sideView}
		bind:element={sidePanelElement}
		{workspace}
		{areas}
		{marks}
		muted={!workflow.readiness.complete}
	/>
{/snippet}

{#snippet layersControl()}
	{#if workspace.layers.length}
		<Popover.Root bind:open={layersOpen}>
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
				<DeferredComponent
					load={() => import('#lib/components/layers/GroupedLayers.svelte')}
					props={{ layers: workspace.layers, resultAbove: workspace.resultAbove }}
					failureTitle={msg.layers_load_failed()}
					loadingMessage={msg.spinner_loading()}
				/>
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
			{...{ [TOUR_RESULTS_ATTR]: results.metrics.length > 0 }}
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
					frame={paintFrame}
					staged={stagedFrame}
					onTilesReady={tilesReady}
					grain="grid_cell"
					metricLabel={paintedLabel}
					metricUnit={paintedUnit}
					pending={switching}
					regionBounds={layerState.regionBounds}
					regionLoading={layerState.regionBoundsLoading}
					regionFetchable={layerState.ready}
					regionFallback={!layerState.regionInManifest}
					regionFallbackGeometry={layerState.regionPreviewGeometry}
					visible={results.indicatorVisible && !areaFrame && !selectedFailed}
					areas={areaFrame}
					manifestLayers={layerState.activeLayers}
					manifestVersion={projectWorkspace.data?.prepared_layers.generation ?? null}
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
					<LoadingState message={msg.spinner_loading()} />
				</div>
			{/if}
			<!-- The walking distance an access metric is read at, while one is painted. -->
			{#if showAccessControl && access.answer && access.value !== null}
				<AccessDistanceControl
					{access}
					value={access.value}
					view={access.answer.view}
					class="max-sm:top-16 max-sm:right-14 max-sm:left-3"
				/>
			{/if}
			<!-- How the residents are spread over the painted metric's values. It places
				 itself, so its failure is placed here. -->
			{#if distribution}
				<DeferredComponent
					load={() => import('#lib/components/results/MetricDistribution.svelte')}
					props={{
						projectId: projectStore.id,
						item: distribution.item,
						summary: distribution.summary,
						scale,
						label: paintedLabel,
						unit: paintedUnit,
						cityVersion,
						class: 'max-sm:top-16 max-sm:right-14 max-sm:left-3'
					}}
					failureTitle={msg.distribution_load_failed()}
					failureClass="bg-card absolute inset-x-4 top-4 z-10 rounded-lg shadow-md max-sm:top-16"
				>
					{#snippet pending()}{/snippet}
				</DeferredComponent>
			{/if}
			<!-- The map's status chips, stacked at the top of the map, clear of the city,
				 and below the bar at the top while one is shown, so it never covers
				 them and they never cover each other. -->
			<div
				class={[
					'pointer-events-none absolute left-1/2 z-10 flex -translate-x-1/2 flex-col items-center gap-2',
					showAccessControl || distribution ? 'top-16 max-sm:top-28' : 'top-4 max-sm:top-16'
				]}
			>
				<!-- Why the map paints nothing for the chosen indicator, when it cannot yet:
					 its raster file is not written. Gone as soon as the file is. There is
					 nothing to do but wait. -->
				{#if paintFrame && !paintFrame.rasterUrl && !areaFrame && results.indicatorVisible && !switching}
					<p
						role="status"
						data-testid="map-blocked"
						class="bg-background/90 flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm whitespace-nowrap shadow-md backdrop-blur"
					>
						<Clock class="text-muted-foreground size-4" aria-hidden="true" />
						{msg.map_not_yet()}
					</p>
				{/if}
				{#if results.listFailed || (mapFailed && !areaFrame && results.indicatorVisible)}
					<div
						role="alert"
						data-testid="map-failed"
						class="bg-background/90 flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm whitespace-nowrap shadow-md backdrop-blur"
					>
						<TriangleAlert class="text-destructive size-4" aria-hidden="true" />
						{results.listFailed ? msg.indicator_list_failed() : msg.map_failed()}
						<button
							type="button"
							class="pointer-events-auto font-medium underline underline-offset-2"
							onclick={() => void refetchFailedReads(queryClient)}
						>
							{msg.try_again()}
						</button>
					</div>
				{/if}
				{#if access.failed}
					<p
						role="alert"
						data-testid="access-failed"
						class="bg-background/90 text-destructive rounded-full border px-3 py-1 text-xs whitespace-nowrap shadow-md"
					>
						{msg.access_threshold_failed()}
					</p>
				{/if}
			</div>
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
							classes={areaTally(areas.rows, areaFrame.scale)}
							label={access.legendTitle ?? areaFrame.measure.label}
							countLabel={msg.legend_column_areas()}
							reference={areas.reference}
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
					class={[
						'bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md transition-opacity',
						switching && 'opacity-50'
					]}
				>
					<GraduatedLegend
						{scale}
						classes={results.classes}
						counting={results.classesPending}
						label={(!areas.published && access.legendTitle) || paintedLabel}
						shareBar={!!frame.item.access_key}
						benchmark={frame.item.distribution?.target?.value ?? null}
						about={painted && !frame.item.access_key
							? {
									summary: painted.summary,
									detail: `${painted.paint.unitLabel} · ${painted.paint.grainLabel}`,
									basis: painted.paint.basisNote
								}
							: null}
						visible={results.indicatorVisible}
						opacity={surfaceOpacity.value}
						onOpacity={(value) => surfaceOpacity.set(value)}
						stale={selectedMark === 'stale'}
						collapsed
						onToggleVisible={() => results.setIndicatorVisible(!results.indicatorVisible)}
					/>
				</div>
			{/if}
		</div>
	</div>
{/snippet}
