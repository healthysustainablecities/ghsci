<script lang="ts">
	// Results: a project-scoped, hybrid map + panel view for exploring computed
	// indicator results. The metric picker switches which indicator the map paints.
	//
	// Shows COMPUTED INDICATORS only (no raw-count fallback): the first renderable
	// indicator is auto-selected and painted from its value raster (ADR 0027),
	// classed by a scale computed client-side from its value summary.
	// With nothing computed yet, the page prompts to compute indicators.
	//
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { Clock, TriangleAlert } from '@lucide/svelte';
	import { createAnalysisWorkflowController } from '#lib/analysis/workflowController.svelte.js';
	import { createAnalysisResultsController } from '#lib/analysis/resultsController.svelte.js';
	import { createAnalysisLayersController } from '#lib/analysis/layersController.svelte.js';
	import {
		accessThreshold,
		MIN_THRESHOLD_M,
		type AccessThreshold
	} from '#lib/analysis/accessThreshold.svelte.js';
	import AnalysisRail from '#lib/components/analysis/AnalysisRail.svelte';
	import MapRangeControl from '#lib/components/map/MapRangeControl.svelte';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import RunFailure from '#lib/components/analysis/RunFailure.svelte';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import ResultsMap from '#lib/components/results/ResultsMap.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import WorkflowInspector from '#lib/components/workflow/WorkflowInspector.svelte';
	import WorkflowStatusBar from '#lib/components/workflow/WorkflowStatusBar.svelte';
	import { projectPath } from '#lib/nav/paths.js';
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
	import { analysisPanels } from '#lib/stores/analysisPanels.svelte.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import { queryKeys } from '#lib/api/queryKeys.js';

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
	// metrics whose grains are among this run's scheduled indicator steps.
	const indicatorPhase = $derived(
		workflow.timeline.find((step) => step.key === 'indicator_computation')
	);
	const upcomingCatalog = catalogMetricsQuery(() => indicatorPhase?.status === 'running');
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
		analysisPanels.setActivePanel('areas');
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
		const ramp = (classes: number) => paletteRamp(prefsStore.prefs.palette, classes);
		return { summary, measure: areaMeasure, scale: areaScale(rows, areaMeasure.unit, ramp) };
	});
	/** The threshold control is on the map: an access metric is painted. */
	const showAccessControl = $derived(
		access !== null &&
			answer !== null &&
			access.value != null &&
			(!!areaFrame || (!!frame && !areaSlug))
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
			return upcomingTopics(upcomingCatalog.data?.items ?? [], scheduledIndicators);
		},
		selectFamily(key) {
			areaSlug = null;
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
		if (due && !now) analysisPanels.setActivePanel('indicators');
		due = now;
	});
</script>

<svelte:head><title>GHSCI — Analysis</title></svelte:head>

<div class="flex h-full min-h-0 flex-col">
	<h1 class="sr-only">{msg.analysis_page_heading()}</h1>
	<WorkflowStatusBar
		title="Project workflow"
		projectName={projectStore.config?.name ?? ''}
		phases={workflow.timeline}
		running={workflow.workflowActive}
		action={workflow.barAction}
		affected={workflow.affected}
		detailsOpen={workflow.inspectorOpen}
		onDetailsToggle={workflow.toggleInspector}
		onAction={workflow.handleBarAction}
		onCheckForUpdates={workflow.checkForSourceUpdates}
		onPhaseAction={workflow.rerunPhase}
	/>

	{#if projectStore.id && !workflow.readiness.complete}
		<!-- Not dismissible: this IS the state of the surface, and the run control
			 above is disabled because of it. Links to the FIRST gap — the same
			 `missingRequired` order the Overview checklist and the settings footer
			 walk, so all three name the same next section. -->
		<div class="shrink-0 px-4 py-3">
			<InlineMessage
				variant="warning"
				title="Setup incomplete"
				description={`${workflow.readiness.missingRequired.map((s) => s.label).join(', ')} ${
					workflow.readiness.missingRequired.length === 1 ? 'is' : 'are'
				} required before the analysis can run.`}
				actionHref={projectPath(projectStore.id, workflow.readiness.missingRequired[0].href)}
				actionLabel={`Go to ${workflow.readiness.missingRequired[0].label}`}
			/>
		</div>
	{/if}

	<div class="relative flex min-h-0 flex-1 overflow-hidden">
		<div class="relative min-h-0 min-w-0 flex-1">
			{#if !projectStore.id}
				<!-- redirecting to the selector -->
			{:else if projectWorkspace.isPending || analysisState.isPending}
				<LoadingState message="Loading results…" />
			{:else if projectWorkspace.isError && !projectWorkspace.data}
				<!-- Only when there is nothing to show. A poll that fails with results
					 already on screen (a deploy restarting the server, a dropped
					 connection) keeps them: see the reconnecting notice below. -->
				<div class="text-destructive flex h-full items-center justify-center text-sm">
					Could not load results. Is the backend running?
				</div>
			{:else}
				<!-- The map is the SHELL, not a branch. Nothing — not a run, not a failure,
				 not an empty project — replaces it, because unmounting MapLibre resets the
				 camera, re-raises the reveal curtain and re-fits: the flash and layout jump
				 this workspace used to show every time a run crossed `viewable`.
				 Progress reports once, in the workflow bar, with per-task detail behind its
				 Details inspector. A failure reports as a banner over a live map. -->
				{@render resultsView()}
			{/if}
		</div>
		<WorkflowInspector
			open={workflow.inspectorOpen}
			title="Project workflow"
			summary={workflow.summary}
			phases={workflow.timeline}
			onClose={workflow.closeInspector}
		>
			<!-- Diagnostics dock into the SAME inspector rather than opening a second
				 destination. The inspector stays presentational — it never learns about
				 projects, run ids or retry handlers; the page owns all of that. -->
			{#if workflow.failedRunId}
				<RunFailure
					projectId={projectStore.id}
					runId={workflow.failedRunId}
					fallbackError={null}
					onRebuild={workflow.rebuild}
					rebuilding={workflow.rebuilding}
					onCheckForUpdates={workflow.checkForSourceUpdates}
				/>
			{/if}
		</WorkflowInspector>
	</div>
</div>

{#snippet resultsView()}
	<!-- Hybrid layout: linked map on the left, results panel on the right. -->
	<div class="flex h-full flex-col">
		<!-- `flex-col-reverse` on a phone, `flex-row` from sm up. The rail is FIRST in
			 the DOM (it is the navigation, so it should come first for a screen reader
			 and for tab order), and column-reverse is what puts it visually at the
			 BOTTOM on a phone without `order` utilities fighting that. -->
		<div class="flex min-h-0 flex-1 flex-col-reverse sm:flex-row">
			<!-- The rail renders the panel REGISTRY (lib/analysis/panels.ts) and knows
				 nothing about any panel. It was ~250 lines of inline markup here with
				 the section chrome copied three times; adding a fourth panel is now one
				 registry entry and one component. It is also the responsive shell:
				 left column at sm+, bottom sheet on a phone, by CSS alone. -->
			<svelte:boundary onerror={(e) => console.error('analysis rail failed to render', e)}>
				<AnalysisRail {workspace} />
				{#snippet failed(error, reset)}
					<RenderFailure title={msg.boundary_analysis_panel_failed()} {error} {reset} />
				{/snippet}
			</svelte:boundary>

			<div
				class="relative min-h-0 w-full min-w-0 flex-1"
				data-tour={TOUR_ANCHORS.map}
				{...{ [TOUR_RESULTS_ATTR]: pickableMetrics.length > 0 }}
			>
				<!-- A failure explains itself WITHOUT taking the surface: the map keeps
					 working while the banner names what broke and routes to the full
					 diagnostics in the inspector. InlineMessage sets role/aria-live itself,
					 which is what replaces the `role="alert"` that RunFailure used to carry
					 when it owned the page. -->
				{#if projectWorkspace.isError}
					<!-- The last poll failed and the map holds the results it had. Says
						 why nothing moves; gone with the next answer. -->
					<div class="bg-card absolute inset-x-3 top-3 z-10 rounded-lg shadow-lg">
						<InlineMessage
							variant="info"
							title={msg.analysis_reconnecting()}
							description={msg.analysis_reconnecting_hint()}
						/>
					</div>
				{:else if workflow.capacityWait}
					<!-- Sits where the failure banner sits, but reads as a wait rather
						 than a fault: `info` keeps `role="status"`/`aria-live="polite"`, so
						 a screen reader is told once, calmly, instead of being interrupted
						 by an alert for something that is not broken. No dismiss — the
						 condition is the server's to clear, not the reader's. -->
					<div class="bg-card absolute inset-x-3 top-3 z-10 rounded-lg shadow-lg">
						<InlineMessage
							variant="info"
							title="Waiting for capacity"
							description={workflow.capacityWait}
						/>
					</div>
				{:else if workflow.showFailureBanner && !workflow.inspectorOpen}
					<!-- Not while the inspector is open: the failure card there says the
						 same thing, with the action. -->
					<!-- bg-card under the message is load-bearing: InlineMessage's own fill is
						 a 10% tint, which is legible on a card and unreadable over a basemap.
						 The opaque layer gives the tint something to composite against. -->
					<div class="bg-card absolute inset-x-3 top-3 z-10 rounded-lg shadow-lg">
						<InlineMessage
							variant="error"
							title="Analysis stopped"
							description="The latest run did not finish. Open diagnostics to see the cause and the safe recovery action."
							actionLabel="View diagnostics"
							onAction={workflow.openInspector}
							onDismiss={workflow.dismissFailure}
						/>
					</div>
				{/if}
				<!-- MapLibre's style/tile edge cases are throw-prone; a boundary keeps a
					 map failure local (panel + workflow bar stay usable) instead of
					 blanking the SPA. reset() re-renders the map from current state. -->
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
						visible={results.indicatorVisible && !areaFrame}
						areas={areaFrame}
						manifestLayers={layerState.activeLayers}
						manifestVersion={prepared?.generation ?? null}
					/>
					{#snippet failed(error, reset)}
						<RenderFailure title={msg.boundary_map_failed()} {error} {reset} />
					{/snippet}
				</svelte:boundary>

				<!-- No empty-state text over the basemap. It sat across the middle of the
					 region, and it duplicated what the workflow bar already states directly
					 above: which phases have run, which are invalidated, and the button to
					 run them. The map shows the study area; the bar explains its state. -->
				<!-- Switching metric. The dimmed choropleth says SOMETHING is happening; this
					 says what. Plain <LoadingState>, no size override and no styling of our
					 own, so it is pixel-identical to "Loading map…" / "Loading results…" /
					 "Opening project…" — one waiting idiom everywhere. Its page variant
					 centres itself in a full-height box, which is what `inset-0` gives it.
					 Non-interactive: the previous frame stays painted underneath. -->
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
						readout={cityShare === undefined
							? null
							: cityShare === null
								? '—'
								: shareText(cityShare)}
						explanation={cityShare == null || answer.view.published.scoring !== 'binary'
							? null
							: msg.access_threshold_explanation({
									share: `<b>${shareText(cityShare)}</b>`,
									distance: `<b>${metres(access.value)}</b>`,
									minutes: minutes(access.value),
									destination: answer.view.destination
								})}
						onCommit={(v) => store.set(v)}
						ariaLabel={msg.access_view_threshold({ distance: formatNumber(access.value) })}
					/>
				{/if}
				<!-- The map's status chips, stacked at the top of the map, clear of the city,
					 and below the threshold control while it is shown, so it never covers
					 them and they never cover each other. -->
				<div
					class={[
						'pointer-events-none absolute left-1/2 z-10 flex -translate-x-1/2 flex-col items-center gap-2',
						showAccessControl ? 'top-16 max-sm:top-14' : 'top-4'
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
					{#if results.failed && !areaFrame && results.indicatorVisible}
						<p
							role="alert"
							data-testid="map-failed"
							class="bg-background/90 flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm whitespace-nowrap shadow-md backdrop-blur"
						>
							<TriangleAlert class="text-destructive size-4" aria-hidden="true" />
							{msg.map_failed()}
						</p>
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
				<!-- Floating legend over the map (Felt/Kepler style). Shown once a frame is
						 painted; describes that committed frame (paintedLabel) and dims in sync
						 with the map while a newer metric is loading. It carries the layer's ⓘ
						 and eye, so it stays when the surface is hidden — it is how the surface
						 comes back. -->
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
							/>
						</div>
					{/if}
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
							about={painted && !gridAccessKey
								? {
										summary: painted.summary,
										detail: `${painted.paint.unitLabel} · ${painted.paint.grainLabel}`,
										basis: painted.paint.basisNote
									}
								: null}
							visible={results.indicatorVisible}
							onToggleVisible={() => results.setIndicatorVisible(!results.indicatorVisible)}
						/>
					</div>
				{/if}
			</div>
		</div>
	</div>
{/snippet}
