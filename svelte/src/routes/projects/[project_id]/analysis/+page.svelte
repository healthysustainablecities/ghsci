<script lang="ts">
	// Analysis: the map, full height, with the indicator list in a fixed side
	// panel (Downloads and the user's areas drill in at its foot), the layers in
	// the map's control group and a minimal legend. The run is the project layout's
	// (`currentRun`): its state is in the top bar, its details in the panel beside.
	//
	// Shows COMPUTED INDICATORS only (no raw-count fallback): the first renderable
	// indicator is auto-selected and painted from its value raster (ADR 0027),
	// classed by a scale computed client-side from its value summary.
	// With nothing computed yet, the page prompts to compute indicators.
	//
	import { untrack, type ComponentProps } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { ChevronDown, Clock, Layers, TriangleAlert } from '@lucide/svelte';
	import { MediaQuery, SvelteURL } from 'svelte/reactivity';
	import {
		createAnalysisResultsController,
		type PaintFrame,
		type ResultFrame
	} from '#lib/analysis/resultsController.svelte.js';
	import { createAnalysisLayersController } from '#lib/analysis/layersController.svelte.js';
	// The side panel's views and the layer list load after the map: they carry the
	// search list, the style controls and the download list, none of which the
	// first paint needs.
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import { indicatorMarks } from '#lib/analysis/indicatorMarks.js';
	import { surfaceOpacity } from '#lib/analysis/surfaceOpacity.svelte.js';
	import { analysisStateQuery } from '#lib/api/analysis.js';
	import { getProjectReadiness } from '#lib/settings/readiness.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import {
		createAccessController,
		type AccessLegend
	} from '#lib/analysis/accessController.svelte.js';
	import { createAreasController } from '#lib/analysis/areasController.svelte.js';
	import AnalysisSidePanel, {
		type SideView
	} from '#lib/components/analysis/AnalysisSidePanel.svelte';
	import AccessDistanceControl from '#lib/components/analysis/AccessDistanceControl.svelte';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import ResultsMap from '#lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '#lib/onboarding/tourAnchors.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import type { AccessMode, AccessView } from '#lib/api/access.js';
	import { foldClasses, percentText, type ClassTally } from '#lib/choropleth/index.js';
	import { projectWorkspaceQuery } from '#lib/api/workspace.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { areaTally } from '#lib/components/analysis/areaModel.js';
	import { nextShown } from '#lib/components/layers/surfaces.js';
	import { upcomingTopics, type PickableMetric } from '#lib/components/analysis/indicatorModel.js';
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
	/** The address on screen. After `replaceState`, and on Back to an entry it changed,
	 *  `page.url` is still the address from before the change. */
	const visibleUrl = () => page.shallow?.url ?? page.url;
	// What the page is asked to open on: the address it arrived at, then each later link's,
	// never what the page itself writes there.
	const arrival = { from: page.url.href, url: visibleUrl() };
	const requested = () => (page.url.href === arrival.from ? arrival.url : page.url).searchParams;
	const results = createAnalysisResultsController(
		projectId,
		() =>
			projectWorkspace.isError && projectWorkspace.data?.indicator_reads_paused
				? undefined
				: projectWorkspace.data,
		() => requested().get('metric')
	);
	const layerState = createAnalysisLayersController(
		projectId,
		() => projectWorkspace.data?.prepared_layers,
		() => projectStore.config?.region ?? null
	);
	const analysisState = analysisStateQuery(projectId);
	/** Null until its host, which the project layout loads, is there. */
	const run = $derived(currentRun.current);
	const readiness = $derived(getProjectReadiness(projectStore.config));
	const workspaceFailure = lastFailure(projectWorkspace);
	const analysisFailure = lastFailure(analysisState);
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
		const id = requested().get('layer');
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

	// What the indicator panel previews while a run computes: the catalog's
	// metrics whose grains are among this run's scheduled indicator steps. With
	// nothing published and no run computing (never run, setup incomplete) it
	// previews the whole catalog, greyed.
	const indicatorPhase = $derived(run?.phases.find((step) => step.key === 'indicator_computation'));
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
			opens: !!projectStore.config?.custom_areas?.report_by_areas && !requested().has('layer'),
			// Read late: the two controllers read each other.
			get access() {
				return access;
			}
		}),
		() => (sideView = 'areas'),
		() => {
			if (accessMode === 'distance' || visibleUrl().searchParams.has('metric')) writeView();
		}
	);
	const areaFrame = $derived(areas.frame);
	/** The result to show: the areas' or the grid's. An access one is read as the reader
	 *  has chosen, and the squares wait for that (`picture`). */
	const readItem = $derived(areas.published ?? results.frame?.item ?? null);
	// Read once. It stays from one access metric to the next, and says nothing of a metric
	// without a distance.
	let accessMode = $state<AccessMode>(
		requested().get('view') === 'distance' ? 'distance' : 'within'
	);
	/** The address opens the map on screen: its metric, and how its access is read. */
	function writeView() {
		const url = new SvelteURL(visibleUrl().href);
		const metric = areas.measure?.key ?? results.selectedFamilyKey;
		if (metric) url.searchParams.set('metric', metric);
		if (accessMode === 'distance') url.searchParams.set('view', accessMode);
		else url.searchParams.delete('view');
		// A link to an input layer hides the indicator.
		url.searchParams.delete('layer');
		replaceState(url, {});
	}
	const access = createAccessController(() => ({
		projectId: projectId(),
		key: readItem?.access_key ?? null,
		version: readItem?.result_set_id ?? null,
		areas: areas.published !== null,
		mode: accessMode
	}));
	// --- the squares on screen ------------------------------------------------------
	type LegendWords = Omit<AccessLegend, 'about' | 'formatUnit'> &
		Pick<ComponentProps<typeof GraduatedLegend>, 'about' | 'formatUnit'>;
	/** The legend's words for a metric read as it is. A unit that explains itself in
	 *  brackets ("score (0 to 100)") is left to the information button. */
	const wordsOf = (name: string, unit: string): LegendWords => ({
		title: unit && !unit.includes('(') ? `${name} (${unit})` : name,
		fullName: name,
		notes: [],
		...(unit.startsWith('%') && { formatUnit: percentText })
	});
	/** All the page says of the squares on the map. It is held whole: colours, title,
	 *  shares and chart change together, once the next tiles are in. */
	type Picture = {
		projectId: string;
		frame: ResultFrame;
		metric: PickableMetric | null;
		paint: PaintFrame;
		legend: LegendWords;
		/** The squares and residents per class of `paint`; null while unknown. */
		classes: ClassTally | null;
		counting: boolean;
		/** The access answer it is drawn from, for an access metric. */
		access: { mode: AccessMode; view: AccessView; tally: ClassTally | null } | null;
	};
	const answered = $derived(
		access.answer && { mode: access.mode, view: access.answer.view, tally: access.tally }
	);
	/** The squares of the reader's choice; null while the walking distance is on its way,
	 *  since the published ones would say something else. */
	const wanted = $derived.by<Picture | null>(() => {
		const { frame, paintFrame, paintedMetric, paintedLabel, paintedUnit, classes, classesPending } =
			results;
		const { paint, legend, reading } = access;
		if (!frame || !paintFrame) return null;
		const of = areas.published ? null : answered;
		if (!areas.published && accessMode === 'distance' && reading) return null;
		const painted = (of && paint) || paintFrame;
		return {
			projectId: projectId(),
			frame,
			metric: paintedMetric,
			paint: painted,
			legend: (of && legend) || {
				...wordsOf(paintedLabel, paintedUnit),
				about: paintedMetric && {
					summary: paintedMetric.summary,
					detail: `${paintedUnit} · ${paintedMetric.paint.grainLabel}`,
					basis: paintedMetric.paint.basisNote
				}
			},
			classes: of ? of.tally && foldClasses(of.tally, painted.scale.breaks) : classes,
			counting: !of && classesPending,
			access: of
		};
	});
	let held = $state.raw<Picture | null>(null);
	const picture = $derived(results.frame && held?.projectId === projectId() ? held : wanted);
	const urlsOf = (paint: PaintFrame | undefined) =>
		[paint?.rasterUrl, paint?.noneUrl].filter((url) => url != null);
	const nextUrls = $derived.by(() => {
		const shown = urlsOf(picture?.paint);
		return urlsOf(wanted?.paint).filter((url) => !shown.includes(url));
	});
	const next = rasterReady(() => nextUrls);
	const paintedTileJsons = [
		useRasterTileJson(() => picture?.paint.rasterUrl ?? null),
		useRasterTileJson(() => picture?.paint.noneUrl ?? null)
	];
	const rasterFailed = $derived(paintedTileJsons.map((one) => one.failed).includes(true));
	const viewGone = $derived(rasterFailed && !!picture?.access?.view.exploratory);
	let committed: ResultFrame | null = null; // not reactive: read only by the effect below
	$effect(() => {
		const { frame, paintFrame, stagedFrame } = results;
		const ready = next.ready;
		// A new frame came with its tiles in: the controller has waited for them.
		const arrived = frame !== committed && wanted?.paint === paintFrame;
		committed = frame;
		// Nothing is held under the areas: the squares are off the map. Nor a view whose
		// raster is gone, which the controller answers for.
		if (!frame || areas.published || viewGone) held = null;
		else if (wanted && (arrived || (ready && !(nextUrls.length && stagedFrame)))) held = wanted;
	});
	const stagedFrame = $derived(
		results.stagedFrame ?? (nextUrls.length ? (wanted?.paint ?? null) : null)
	);
	const tilesReady = (url: string) => {
		next.tilesReady(url);
		results.tilesReady(url);
	};
	// The metric still on screen, picked again: its raster is on the map, not staged there.
	$effect(() => {
		const url = results.stagedFrame?.rasterUrl;
		if (url && urlsOf(picture?.paint).includes(url)) untrack(() => results.tilesReady(url));
	});
	/** Another metric than the one on screen is on its way. */
	const switching = $derived(
		results.switching || (!!results.frame && picture?.frame.item.slug !== results.frame.item.slug)
	);
	const paintedLabel = $derived(picture?.metric?.label ?? picture?.frame.item.name ?? '');
	const paintedUnit = $derived(picture?.metric?.paint.unitLabel ?? '');
	/** What the access control speaks of: the map's answer, or the latest while the map has
	 *  nothing yet. */
	const controlled = $derived.by(() => {
		if (areas.published) return areaFrame ? answered : null;
		if (!results.frame || !results.indicatorVisible) return null;
		return picture ? picture.access : answered;
	});
	/** The access control is on the map: an access metric is painted. */
	const showAccessControl = $derived(
		!!controlled && (accessMode === 'distance' || (!!access.answer && access.value !== null))
	);
	/** Nothing will paint for the chosen metric: its distribution, or the raster the map
	 *  is given, could not be read. */
	const mapFailed = $derived(results.failed || rasterFailed);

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
			// The phone's sheet closes once a pick lands.
			pickerOpen = false;
			results.selectFamily(key);
			// After the pick: the address then names it.
			areas.select(null);
			// A pick is shown, whatever was hidden before it.
			results.setIndicatorVisible(true);
		},
		get layers() {
			return layerState.layers;
		},
		get resultAbove() {
			return !!areaFrame || (!!picture && results.indicatorVisible);
		},
		get reports() {
			const reports = projectWorkspace.data?.reports;
			// The workflow state can lead the workspace by a poll.
			const making = !!run?.phases.some(
				(step) => step.key === 'report_generation' && step.status === 'running'
			);
			return {
				status: making ? 'updating' : (reports?.status ?? 'absent'),
				items: reports?.items ?? []
			};
		},
		updateReport: () => void run?.rerunPhase('report_generation'),
		get runActive() {
			return run?.running ?? false;
		},
		get pendingPhases() {
			return run?.pendingPhases ?? [];
		}
	};

	// A run that computed indicators ends on them: they are what it was for. Due
	// from the moment the run queues them, so a phase over between two polls
	// (results reused from cache) still counts.
	const indicatorsDue = $derived(
		!!run?.pendingPhases.includes('indicator_computation') ||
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
	// earlier run in the panel changes neither the list nor the legend. While a run
	// goes the list is plain: the run is about to change both.
	const marks = $derived(
		!run || run.running
			? new Map<string, 'stale' | 'failed'>()
			: indicatorMarks(results.metrics, run.staleIndicators, run.failedIndicators)
	);
	const selectedMark = $derived(
		results.selectedFamilyKey ? marks.get(results.selectedFamilyKey) : undefined
	);
	const selectedFailed = $derived(selectedMark === 'failed');
	/** The painted metric's distribution is on the map, where the access control
	 *  goes: the server gives an access metric none, so they never meet. */
	const distribution = $derived(
		picture?.frame.item.distribution &&
			!areas.published &&
			!selectedFailed &&
			results.indicatorVisible
			? picture.frame
			: null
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
			 already on screen keeps them: the top bar says it is reconnecting. -->
		<div class="text-destructive flex h-full items-center justify-center text-sm">
			{msg.analysis_load_failed()}
		</div>
	{:else}
		<!-- The map is the SHELL, not a branch. Nothing — not a run, not a failure,
			 not an empty project — replaces it, because unmounting MapLibre resets the
			 camera, re-raises the reveal curtain and re-fits. Every run state, the
			 failures included, is the top bar's to say. -->
		{@render resultsView()}
	{/if}
</div>

{#snippet sidePanel()}
	<AnalysisSidePanel
		bind:view={sideView}
		bind:element={sidePanelElement}
		{workspace}
		{areas}
		{marks}
		muted={!readiness.complete}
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
				side="left"
				align="center"
				sideOffset={8}
				collisionPadding={8}
				class="flex max-h-[70vh] w-80 max-w-(--bits-popover-content-available-width) flex-col p-3"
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
				<!-- Phone: the painted indicator, which opens the list's sheet. With no side
					 panel and the sheet closed, it stands in for the tour's panel steps. -->
				<div class="absolute top-3 right-14 left-3 z-20">
					<div class="bg-card flex h-11 w-full items-center rounded-xl border shadow-md">
						<div class="flex h-full min-w-0 flex-1" data-tour={TOUR_ANCHORS.rail}>
							<button
								type="button"
								onclick={() => (pickerOpen = true)}
								data-tour={TOUR_ANCHORS.indicator}
								class="flex h-full min-w-0 flex-1 items-center gap-2.5 px-3.5 text-left text-sm font-medium"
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
					frame={picture?.paint ?? null}
					staged={stagedFrame}
					onTilesReady={tilesReady}
					grain="grid_cell"
					metricLabel={paintedLabel}
					metricUnit={paintedUnit}
					waiting={switching ? msg.loading_named({ name: results.selectedLabel }) : null}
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

			<!-- How an access metric is read, while one is painted. -->
			{#if showAccessControl && controlled}
				{@const walk = controlled.mode === 'distance' ? controlled.tally : null}
				<AccessDistanceControl
					{access}
					mode={accessMode}
					onMode={(mode) => {
						accessMode = mode;
						writeView();
					}}
					value={access.value}
					view={(accessMode === 'within' && access.answer?.view) || controlled.view}
					tally={walk}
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
						scale: picture?.paint.scale ?? results.scale,
						label: paintedLabel,
						unit: paintedUnit,
						city: distribution.city,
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
					showAccessControl || distribution ? 'top-16' : 'top-4',
					// On a phone the access bar has two lines (AccessDistanceControl).
					showAccessControl ? 'max-sm:top-36' : distribution ? 'max-sm:top-28' : 'max-sm:top-16'
				]}
			>
				{#if results.refreshing && !areaFrame && results.indicatorVisible}
					<p role="status" class="bg-background/90 rounded-full border px-3 py-1 text-xs shadow-md">
						{msg.analysis_previous_results()}
					</p>
				{/if}
				<!-- Why the map paints nothing for the chosen indicator, when it cannot yet:
					 its raster file is not written. Gone as soon as the file is. There is
					 nothing to do but wait. -->
				{#if picture && !urlsOf(picture.paint).length && !areaFrame && results.indicatorVisible && !switching}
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
			<!-- The legend: title, ⓘ, eye, opacity and the bar of colours; its class
				 table is one click away. It stays when the surface is hidden: it is
				 how the surface comes back. -->
			{#if areaFrame}
				<!-- No colours to key when the areas overlap: the map draws outlines. -->
				{#if !areaFrame.summary.file_overlaps}
					{@const { label, unitLabel } = areaFrame.measure}
					{@const words = access.legend ?? wordsOf(label, unitLabel)}
					<div
						data-testid="areas-legend"
						class="bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md"
					>
						<GraduatedLegend
							scale={areaFrame.scale}
							classes={areaTally(areas.rows, areaFrame.scale)}
							title={words.title}
							fullName={words.fullName}
							format={words.format}
							formatUnit={words.formatUnit}
							countLabel={msg.legend_column_areas()}
							reference={areas.reference}
						/>
					</div>
				{/if}
			{:else if selectedFailed}
				<!-- The chosen indicator failed: said where its legend would be. The
					 way to the reason is the run panel; Run again is the top bar's. -->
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
							onclick={currentRun.open}
						>
							{msg.indicator_failed_log()}
						</button>
					</span>
				</div>
			{:else if picture}
				<!-- Opaque, so its small text keeps its contrast over any map (WCAG 1.4.3). -->
				<div
					data-testid="results-legend"
					class={[
						'bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md transition-opacity',
						switching && 'dim-late'
					]}
				>
					<GraduatedLegend
						{...picture.legend}
						scale={picture.paint.scale}
						classes={picture.classes}
						counting={picture.counting}
						benchmark={picture.frame.item.distribution?.target?.value ?? null}
						visible={results.indicatorVisible}
						opacity={surfaceOpacity.value}
						onOpacity={(value) => surfaceOpacity.set(value)}
						stale={selectedMark === 'stale'}
						onToggleVisible={() => results.setIndicatorVisible(!results.indicatorVisible)}
					/>
				</div>
			{/if}
		</div>
	</div>
{/snippet}
