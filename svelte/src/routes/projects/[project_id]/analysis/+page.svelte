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
	import {
		accessThreshold,
		MIN_THRESHOLD_M,
		type AccessThreshold
	} from '#lib/analysis/accessThreshold.svelte.js';
	import MapRangeControl from '#lib/components/map/MapRangeControl.svelte';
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
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import {
		areaCsv,
		areaMeasures,
		areaRows,
		areaScale,
		areaTally,
		type AreaFrame
	} from '#lib/components/analysis/areaModel.js';
	import { upcomingTopics } from '#lib/components/analysis/indicatorModel.js';
	import { mapRamp } from '#lib/components/layers/palettes.js';
	import { nextShown } from '#lib/components/layers/surfaces.js';
	import { rangeOfMetric, scaleOfMetric } from '#lib/colours/index.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn, formatHeadline, formatNumber, WIDE_SCREEN } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { refetchFailedReads } from '#lib/api/queryClient.js';
	import { queryKeys } from '#lib/api/queryKeys.js';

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
	let sideView = $state<'indicators' | 'downloads' | 'areas'>('indicators');
	let pickerOpen = $state(false);

	const prepared = $derived(projectWorkspace.data?.prepared_layers);
	// `pipeline_running` is part of readiness, not just `has_data`: during a rebuild
	// the manifest still serves the PREVIOUS generation's layers (they are file- and
	// tile-backed), but every per-layer GeoJSON read 409s because a subprocess holds
	// the project DB. Without this the map would trade an empty surface for a wall of
	// failed requests.
	const ready = $derived(layerState.ready);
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
	const upcomingCatalog = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: indicatorsRunning || results.metrics.length === 0
	}));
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
	const citySummary = citySummaryQuery(projectId, () =>
		areaVersion ? resultSets(projectWorkspace.data?.city_indicators.items) : null
	);
	const areaCatalog = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: areaVersion !== null
	}));
	// The areas keep a hidden metric (their own surface), not an off one.
	const measures = $derived(
		areaMeasures(
			areaSummary.data,
			(areaCatalog.data?.items ?? []).filter((metric) => metric.display !== 'off'),
			citySummary.data?.figures ?? []
		)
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
		if (!id || openedOnAreas === id || page.url.searchParams.has('layer')) return;
		if (!projectStore.config?.custom_areas?.report_by_areas) return;
		if (!areaSummary.data?.features.length || !measures.length) return;
		openedOnAreas = id;
		areaSlug = measures.some((item) => item.slug === OPENING_MEASURE)
			? OPENING_MEASURE
			: measures[0].slug;
		sideView = 'areas';
	});
	// --- access at the reader's walking distance ---------------------------------
	// An access metric on the map (its squares, or the areas' twin) is read at the
	// distance the one-row control holds: the city figure, the squares (a value
	// raster the view writes, painted like the published one) and the areas.
	const gridAccessKey = $derived(
		/^pct_access_500m_(.+)_score$/.exec(results.paintedMetric?.paint.item.slug ?? '')?.[1] ?? null
	);
	const areaAccessKey = $derived(
		/^area_pop_pct_access_500m_(.+)_score$/.exec(areaSlug ?? '')?.[1] ?? null
	);
	const accessKey = $derived(areaSlug ? areaAccessKey : gridAccessKey);
	let access = $state<AccessThreshold | null>(null);
	$effect(() => {
		const id = projectStore.id;
		const key = accessKey;
		const areas = areaAccessKey !== null;
		if (!id || !key) {
			access = null;
			return;
		}
		const store = accessThreshold(id, key, areas);
		access = store;
		return () => store.dispose();
	});
	// What is on screen is the latest answer, read at its own distance. The readout
	// and its sentence speak only for the distance the control holds: while that is
	// still being read they wait, so a new distance never shows an old share.
	const answer = $derived(access?.answer ?? null);
	const cityShare = $derived(access?.current?.view.groups[0]?.value);
	const shareText = (value: number) =>
		`${formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
	const metres = (value: number) => `${formatNumber(value)} m`;
	const minutes = (value: number) => Math.round(value / 80);
	/** The legend's title at the answered distance. */
	const accessTitle = $derived(
		answer &&
			msg.access_threshold_legend({
				distance: metres(answer.threshold),
				destination: answer.view.destination_indefinite
			})
	);

	// The squares at the distance: once a view answers, it is the map — its raster,
	// painted like the published one (only the address changes), or nothing when it
	// has none. The next raster loads unseen and shows once its tiles are in.
	const viewActive = $derived(!areaSlug && gridAccessKey !== null && answer !== null);
	const viewUrl = $derived(
		viewActive && answer?.view.raster_key
			? `/api/v1/projects/${projectStore.id}/rasters/${answer.view.raster_key}.json`
			: null
	);
	/** The view raster committed to the map, per destination. */
	let committed = $state<{ key: string; url: string | null } | null>(null);
	const shownViewUrl = $derived(
		viewActive && committed?.key === gridAccessKey ? committed.url : undefined
	);
	const commit = (url: string | null) => {
		if (gridAccessKey) committed = { key: gridAccessKey, url };
	};
	$effect(() => {
		const url = viewUrl;
		if (!viewActive) return;
		if (!url) {
			commit(null);
			return;
		}
		const timer = setTimeout(() => commit(url), 2_500);
		return () => clearTimeout(timer);
	});
	const paintFrame = $derived(
		results.paintFrame && shownViewUrl !== undefined
			? { ...results.paintFrame, rasterUrl: shownViewUrl }
			: results.paintFrame
	);
	/** Nothing will paint for the chosen metric: its distribution, or the raster the map
	 *  is given, could not be read. */
	const paintedTileJson = useRasterTileJson(() => paintFrame?.rasterUrl ?? null);
	const mapFailed = $derived(results.failed || paintedTileJson.failed);
	const stagedFrame = $derived(
		results.stagedFrame ??
			(results.paintFrame && viewUrl && viewUrl !== paintFrame?.rasterUrl
				? { ...results.paintFrame, rasterUrl: viewUrl }
				: null)
	);
	const tilesReady = (url: string) => {
		if (url === viewUrl) commit(url);
		else results.tilesReady(url);
	};
	// The server prunes old view rasters: one gone is read again, once per address.
	const viewTileJson = useRasterTileJson(() => viewUrl);
	const queryClient = useQueryClient();
	const retried: string[] = []; // not reactive: read only by the effect below
	let retrying: string | null = null;
	$effect(() => {
		const url = viewUrl;
		if (!url || !viewTileJson.failed || retried.includes(url)) return;
		retried.push(url);
		retrying = url;
		access?.refresh();
	});
	$effect(() => {
		void answer;
		if (retrying && retrying === viewUrl) {
			void queryClient.resetQueries({ queryKey: queryKeys.rasterTileJson(retrying) });
			retrying = null;
		}
	});

	const areaMeasure = $derived.by(() => {
		const measure = measures.find((item) => item.slug === areaSlug) ?? null;
		if (!measure || !areaAccessKey || !answer) return measure;
		// The areas of an access metric read against the city at the answered distance.
		return { ...measure, cityValue: answer.view.groups[0]?.value ?? null };
	});
	// The areas of an access metric hold the view's figures at the distance.
	const shownAreaSummary = $derived.by(() => {
		const summary = areaSummary.data;
		const groups = answer?.areaGroups;
		const slug = areaSlug;
		if (!summary || !groups || !slug || !areaAccessKey) return summary;
		const values = new Map(groups.map((group) => [group.feature_id, group.value]));
		return {
			...summary,
			features: summary.features.map((feature) => {
				// No value at this distance: absent, as the summary has it.
				const properties = { ...(feature.properties as Record<string, unknown>) };
				const value = values.get(String(feature.id));
				if (value == null) delete properties[slug];
				else properties[slug] = value;
				return { ...feature, properties };
			})
		};
	});
	const rows = $derived(areaRows(shownAreaSummary, areaMeasure?.slug ?? null));
	const areaFrame = $derived.by<AreaFrame | null>(() => {
		const summary = shownAreaSummary;
		if (!summary || !areaMeasure) return null;
		const { key, topic, unit } = areaMeasure;
		const ramp = (classes: number) => mapRamp(prefsStore.prefs, scaleOfMetric(key, topic), classes);
		return {
			summary,
			measure: areaMeasure,
			scale: areaScale(rows, unit, ramp, rangeOfMetric(key))
		};
	});
	/** The threshold control is on the map: an access metric is painted. */
	const showAccessControl = $derived(
		access !== null &&
			answer !== null &&
			access.value != null &&
			(!!areaFrame || (!!frame && !areaSlug && results.indicatorVisible))
	);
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
			// A pick is shown, whatever was hidden before it.
			results.setIndicatorVisible(true);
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
	/** The painted metric's distribution is on the map, where the threshold control
	 *  goes: the server gives an access metric none, so they never meet. */
	const distribution = $derived(
		frame?.item.distribution &&
			!areaSlug &&
			!areaFrame &&
			!selectedFailed &&
			results.indicatorVisible
			? frame
			: null
	);
	/** Not read while a run replaces them: the reads are refused until it ends. */
	const cityVersion = $derived.by(() => {
		const city = projectWorkspace.data?.city_indicators;
		return city?.status === 'updating' ? null : resultSets(city?.items);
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

<svelte:head><title>GHSCI — Analysis</title></svelte:head>

<div class="relative flex h-full min-h-0 flex-col">
	<h1 class="sr-only">{msg.analysis_page_heading()}</h1>
	{#if !projectStore.id}
		<!-- redirecting to the selector -->
	{:else if (projectWorkspace.isPending && !workspaceFailure.current) || (analysisState.isPending && !analysisFailure.current)}
		<LoadingState message="Loading results…" />
	{:else if !projectWorkspace.data}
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
			<DeferredComponent
				load={() => import('#lib/components/analysis/panels/IndicatorsPanel.svelte')}
				props={{ workspace, marks, muted: !workflow.readiness.complete }}
				failureTitle="Indicator list failed to load"
				loadingMessage={msg.indicators_loading()}
			/>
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
				<DeferredComponent
					load={() => import('#lib/components/analysis/panels/AreasPanel.svelte')}
					props={{ workspace }}
					failureTitle="Areas failed to load"
					loadingMessage={msg.spinner_loading()}
				/>
			{:else}
				<DeferredComponent
					load={() => import('#lib/components/analysis/panels/GroupedDownloads.svelte')}
					props={{ workspace }}
					failureTitle="Downloads failed to load"
					loadingMessage={msg.spinner_loading()}
				/>
			{/if}
		</div>
	{/if}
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
					failureTitle="Layers failed to load"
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
					frame={paintFrame}
					staged={stagedFrame}
					onTilesReady={tilesReady}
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
			<!-- The walking distance an access metric is read at, while one is painted. -->
			{#if showAccessControl && access && answer && access.value != null}
				{@const store = access}
				<MapRangeControl
					value={access.value}
					min={MIN_THRESHOLD_M}
					max={answer.view.horizon_m}
					step={50}
					stops={[400, 800, 1200, 1600, 2000]}
					format={(v) => `${metres(v)} · ${minutes(v)} min`}
					readout={cityShare === undefined ? null : cityShare === null ? '—' : shareText(cityShare)}
					widestReadout={shareText(100)}
					explanation={cityShare == null || answer.view.published.scoring !== 'binary'
						? null
						: msg.access_threshold_explanation({
								share: `<b>${shareText(cityShare)}</b>`,
								distance: `<b>${metres(access.value)}</b>`,
								minutes: minutes(access.value),
								destination: answer.view.destination
							})}
					onCommit={(v) => store.set(v)}
					class="max-sm:top-16 max-sm:right-14 max-sm:left-3"
					ariaLabel={msg.access_view_threshold({ distance: formatNumber(access.value) })}
				/>
			{/if}
			<!-- How the residents are spread over the painted metric's values. No message
				 if it cannot load: the map does not need it. -->
			{#if distribution}
				{#await import('#lib/components/results/MetricDistribution.svelte') then module}
					<module.default
						projectId={projectStore.id}
						item={distribution.item}
						summary={distribution.summary}
						{scale}
						label={paintedLabel}
						unit={paintedUnit}
						{cityVersion}
						class="max-sm:top-16 max-sm:right-14 max-sm:left-3"
					/>
				{:catch}{/await}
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
				{#if showAccessControl && access?.failed}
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
							classes={areaTally(rows, areaFrame.scale)}
							label={(areaAccessKey && accessTitle) || areaFrame.measure.label}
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
						label={(gridAccessKey && accessTitle) || paintedLabel}
						shareBar={gridAccessKey !== null}
						benchmark={frame.item.distribution?.target?.value ?? null}
						about={painted && !gridAccessKey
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
