<script lang="ts">
	// Analysis: the map, full height, with the indicator list in a fixed side
	// panel (Downloads and the user's areas drill in at its foot), the layers in
	// the map's control group and a minimal legend. The run is the root layout's
	// (`currentRun`): its state is in the top bar, its details in the panel beside.
	//
	// Shows COMPUTED INDICATORS only (no raw-count fallback): the first renderable
	// indicator is auto-selected and painted from its value raster (ADR 0027),
	// classed by a scale computed client-side from its value summary.
	// With nothing computed yet, the page prompts to compute indicators.
	import { replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { ChevronDown, Layers, TriangleAlert } from '@lucide/svelte';
	import { MediaQuery, SvelteURL } from 'svelte/reactivity';
	import {
		createAnalysisResultsController,
		type ResultFrame
	} from '#lib/analysis/resultsController.svelte.js';
	import { createPictureController, wordsOf } from '#lib/analysis/pictureController.svelte.js';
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
	import { needs } from '#lib/settings/readiness.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { createAccessController } from '#lib/analysis/accessController.svelte.js';
	import { createAreasController } from '#lib/analysis/areasController.svelte.js';
	import AnalysisSidePanel, {
		type SideView
	} from '#lib/components/analysis/AnalysisSidePanel.svelte';
	import AccessDistanceControl, {
		accessSentence
	} from '#lib/components/analysis/AccessDistanceControl.svelte';
	import { headlinePercent } from '#lib/components/layers/shareText.js';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import ResultsMap from '#lib/components/results/ResultsMap.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { MapNotice } from '#lib/components/ui/map-notice/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '#lib/onboarding/tourAnchors.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import type { AccessMode } from '#lib/api/access.js';
	import { projectWorkspaceQuery, resultVersion } from '#lib/api/workspace.js';
	import { figuresOutdated } from '#lib/workflow/runStatus.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { areaTally } from '#lib/components/analysis/areaModel.js';
	import { nextShown } from '#lib/components/layers/surfaces.js';
	import { upcomingTopics } from '#lib/components/analysis/indicatorModel.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { WIDE_SCREEN } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { refetchFailedReads } from '#lib/api/queryClient.js';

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
	// Read once. It stays from one access metric to the next, and says nothing of a metric
	// without a distance.
	let accessMode = $state<AccessMode>(
		requested().get('view') === 'distance' ? 'distance' : 'within'
	);
	/** Painted by its walking distance: its published raster is not waited for. */
	const byWalk = (item: ResultFrame['item']) => accessMode === 'distance' && !!item.access_key;
	const results = createAnalysisResultsController(
		projectId,
		() =>
			projectWorkspace.isError && projectWorkspace.data?.indicator_reads_paused
				? undefined
				: projectWorkspace.data,
		() => requested().get('metric'),
		byWalk
	);
	const layerState = createAnalysisLayersController(
		projectId,
		() => projectWorkspace.data?.prepared_layers,
		() => projectStore.config?.region ?? null
	);
	const analysisState = analysisStateQuery(projectId);
	/** Null until its host, which the root layout loads, is there. */
	const run = $derived(currentRun.current);
	const incomplete = $derived(needs(projectStore.config).length > 0);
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
	/** The result is hidden from its legend to see the layers under it, with their list open. */
	function keepOpenForLegend(event: PointerEvent): void {
		if ((event.target as Element).closest('[data-testid="results-legend"]')) event.preventDefault();
	}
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
	// The pipeline's produced layers are drawn UNDER the indicator surface, so an input
	// can be overlaid on a result. Which are visible persists per project.
	// With a `region` entry in the manifest, the Input layers checkbox is the ONE
	// control over the boundary — on by default (`seedAnalysisLayers`), and off means off.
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
	/** The squares on screen, held whole until the next ones are in. */
	const squares = createPictureController(
		projectId,
		results,
		access,
		areas,
		() => accessMode,
		byWalk
	);
	const picture = $derived(squares.current);
	/** What the access control speaks of: the map's answer, or the latest while the map has
	 *  nothing yet. */
	const controlled = $derived.by(() => {
		if (areas.published) return areaFrame ? access.answer : null;
		if (!results.frame || !results.indicatorVisible) return null;
		return picture ? picture.access : access.answer;
	});
	/** The access control is on the map: an access metric is painted. */
	const showAccessControl = $derived(
		!!controlled && (accessMode === 'distance' || (!!access.answer && access.value !== null))
	);
	/** Nothing will paint for the chosen metric: its distribution, or the raster the map
	 *  is given, could not be read. */
	const mapFailed = $derived(results.failed || squares.failed);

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
	/** On a phone the legend says the share within the chosen distance, and the control no
	 *  longer does. Null without a legend card to say it in: the control keeps it. */
	const accessHeadline = $derived.by(() => {
		const legend = areaFrame ? !areaFrame.summary.file_overlaps : !!picture && !selectedFailed;
		if (!legend || !showAccessControl || accessMode !== 'within') return null;
		const answer = access.answer;
		const share = answer?.mode === 'within' ? answer.view.groups[0]?.value : undefined;
		// Its room is kept until it is read: the card would move when it comes.
		if (!answer || answer.mode !== 'within' || typeof share !== 'number')
			return { text: '', reading: true };
		return {
			text: accessSentence(headlinePercent(share), answer.threshold, answer.view.destination),
			// The last one stays, dimmed, while the next is read.
			reading: access.current === null
		};
	});
	// On a phone an opened legend scrolls, and leaves free the access bar (11rem with
	// the card's own margin) and the notices under it. A short screen has no such room:
	// there it keeps 9.5rem, enough for its colour key from about 375 px of height (not at 330 px, where the card scrolls to it), as far as that stays under the
	// bar (7.5rem).
	const phoneLegend =
		'phone:max-h-[max(100%-11rem-var(--notices),min(9.5rem,100%-7.5rem))] phone:overflow-y-auto';
	let noticesHeight = $state(0);
	const noticesRoom = $derived(noticesHeight ? `${noticesHeight + 8}px` : '0px');
	/** The painted metric's distribution is on the map, where the access control
	 *  goes: the server gives an access metric none, so they never meet. */
	const distribution = $derived(
		picture?.frame.item.distribution &&
			!areas.published &&
			!selectedFailed &&
			results.indicatorVisible
			? picture
			: null
	);
	/** A painted metric with a whole-city figure and no distribution to chart says it
	 *  in a sentence. An access metric has its own control instead. */
	const headline = $derived.by(() => {
		if (!picture?.metric?.regionSlug || areas.published || selectedFailed) return null;
		if (!results.indicatorVisible) return null;
		const { distribution, access_key, result_set_id } = picture.frame.item;
		// Squares of replaced results stay up while a run writes the new ones; the
		// figures published by then are not theirs.
		const published = projectWorkspace.data?.map_indicators.items;
		if (!published?.some((item) => item.result_set_id === result_set_id)) return null;
		const version = resultVersion(projectWorkspace.data?.city_indicators.items);
		if (distribution || access_key || !version) return null;
		return { metricKey: picture.metric.key, version };
	});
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
		<div class="flex h-full items-center justify-center p-6">
			<InlineMessage
				class="w-full max-w-lg"
				variant="error"
				title={msg.analysis_load_failed()}
				actionLabel={msg.try_again()}
				onAction={() => void refetchFailedReads(queryClient)}
			/>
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
		muted={incomplete}
	/>
{/snippet}

{#snippet headlineSentence()}
	{#if accessHeadline}
		<p
			data-testid="legend-headline"
			class={['phone:block mb-1.5 hidden min-h-12 text-xs', accessHeadline.reading && 'dim-late']}
			aria-busy={accessHeadline.reading}
		>
			{accessHeadline.text}
		</p>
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
				side="left"
				align="center"
				sideOffset={8}
				collisionPadding={8}
				class="flex max-h-[70vh] w-80 max-w-(--bits-popover-content-available-width) flex-col p-3"
				onInteractOutside={keepOpenForLegend}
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
					<div class="bg-card flex h-11.5 w-full items-center rounded-xl border shadow-md">
						<div class="flex h-full min-w-0 flex-1" data-tour={TOUR_ANCHORS.rail}>
							<button
								type="button"
								onclick={() => (pickerOpen = true)}
								data-tour={TOUR_ANCHORS.indicator}
								class="flex h-full min-w-0 flex-1 items-center gap-2.5 px-3.5 text-left text-sm font-medium"
							>
								<span class="min-w-0 flex-1 truncate">
									{areaFrame?.measure.label || squares.label || msg.analysis_choose_indicator()}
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
					staged={squares.staged}
					onTilesReady={squares.tilesReady}
					metricLabel={squares.label}
					metricUnit={squares.unit}
					waiting={squares.switching ? msg.loading_named({ name: results.selectedLabel }) : null}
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
				<AccessDistanceControl
					{access}
					mode={accessMode}
					onMode={(mode) => {
						accessMode = mode;
						writeView();
					}}
					view={(accessMode === 'within' && access.answer?.view) || controlled.view}
					tally={controlled.mode === 'distance' ? controlled.view.classes : null}
					figureInLegend={!!accessHeadline}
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
						item: distribution.frame.item,
						summary: distribution.frame.summary,
						scale: distribution.paint.scale,
						label: squares.label,
						unit: squares.unit,
						city: distribution.frame.city,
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
				bind:clientHeight={noticesHeight}
				class={[
					'pointer-events-none absolute inset-x-3 z-10 flex flex-col items-center gap-2',
					showAccessControl || distribution ? 'top-16' : 'top-4',
					// On a phone the access bar has two lines (AccessDistanceControl).
					showAccessControl
						? 'max-sm:top-40 sm:pointer-coarse:top-28'
						: distribution
							? 'max-sm:top-28'
							: 'max-sm:top-16'
				]}
			>
				<!-- First in the stack, where the distribution's chart goes otherwise. -->
				{#if headline}
					<DeferredComponent
						load={() => import('#lib/components/results/MetricHeadline.svelte')}
						props={{
							projectId: projectStore.id,
							...headline,
							config: projectStore.config ?? {},
							outdated: figuresOutdated(analysisState.data, !!run?.running)
						}}
						failureTitle={msg.distribution_load_failed()}
						failureClass="bg-card pointer-events-auto rounded-lg shadow-md"
					>
						{#snippet pending()}{/snippet}
					</DeferredComponent>
				{/if}
				{#if results.refreshing && !areaFrame && results.indicatorVisible}
					<MapNotice message={msg.analysis_previous_results()} />
				{/if}
				<!-- Why the map paints nothing for the chosen indicator, when it cannot yet:
					 its raster file is not written. Gone as soon as the file is. There is
					 nothing to do but wait. -->
				{#if squares.unwritten && !areaFrame && results.indicatorVisible && !squares.switching}
					<MapNotice tone="waiting" data-testid="map-blocked" message={msg.map_not_yet()} />
				{/if}
				{#if results.listFailed || (mapFailed && !areaFrame && results.indicatorVisible)}
					<MapNotice
						tone="error"
						data-testid="map-failed"
						message={results.listFailed ? msg.indicator_list_failed() : msg.map_failed()}
						actionLabel={msg.try_again()}
						onAction={() => void refetchFailedReads(queryClient)}
					/>
				{/if}
				{#if access.failed}
					<MapNotice
						tone="error"
						data-testid="access-failed"
						message={msg.access_threshold_failed()}
						actionLabel={msg.try_again()}
						onAction={() => access.retry()}
					/>
				{/if}
			</div>
			<!-- The legend: title, ⓘ, eye, opacity and the bar of colours; its class
				 table is one click away. It stays when the surface is hidden: it is
				 how the surface comes back. -->
			{#if areaFrame}
				<!-- No colours to key when the areas overlap: the map draws outlines. -->
				{#if !areaFrame.summary.file_overlaps}
					{const { label, unitLabel } = $derived(areaFrame.measure)}
					{const words = $derived(access.legend ?? wordsOf(label, unitLabel))}
					<div
						data-testid="areas-legend"
						class={[
							'bg-card text-card-foreground absolute bottom-4 left-4 z-10 w-60 rounded-lg border p-2.5 shadow-md',
							phoneLegend
						]}
						style:--notices={noticesRoom}
					>
						{@render headlineSentence()}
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
						phoneLegend,
						squares.switching && 'dim-late'
					]}
					style:--notices={noticesRoom}
				>
					{@render headlineSentence()}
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
