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
	import { goto, replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { analysisStateQuery, resultsCurrent, resultsExist } from '$lib/api/analysis';
	import { useQueryClient } from '@tanstack/svelte-query';
	import {
		startWorkflow,
		workflowRunDetailQuery,
		projectWorkflowStateQuery,
		cancelWorkflow,
		isWorkflowTerminal,
		type WorkflowStartRequest
	} from '$lib/api/workflow';
	import { problemMessage } from '$lib/api/submit';
	import { toast } from 'svelte-sonner';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { Button } from '$lib/components/ui/button';
	import { Play } from '@lucide/svelte';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { activeRunProgress } from '$lib/api/activeRunProgress.svelte';
	import RunFailure from '$lib/components/analysis/RunFailure.svelte';
	import RunProgressSteps from '$lib/components/analysis/RunProgressSteps.svelte';
	import { runProgressQuery, RUN_TERMINAL } from '$lib/api/layers';
	import { liveFromSteps } from '$lib/api/runProgress';
	import { groupByMetricFamily } from '$lib/components/indicators/logical';
	import { api } from '$lib/api/client';
	import { queryKeys } from '$lib/api/queryKeys';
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
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';
	import AnalysisRail from '$lib/components/analysis/AnalysisRail.svelte';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';
	import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import WorkflowStatusBar from '$lib/components/workflow/WorkflowStatusBar.svelte';
	import WorkflowInspector from '$lib/components/workflow/WorkflowInspector.svelte';
	import type { WorkflowPhaseView } from '$lib/components/workflow/model';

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
	// `current` used to read "Re-run analysis", which the reconciler REFUSES to
	// honour — `_NO_LAUNCH_STATUS = {current, incomplete}` (routes/analysis.py:40)
	// returns `run_id: null`. The button was a guaranteed no-op.
	//
	// `current` means the configuration has not changed; it does not mean the upstream
	// data hasn't. OSM, GTFS and population sources drift, so the honest action in
	// that state is a forced refresh of data preparation and its descendants.
	const isCurrent = $derived(analysis?.overall_status === 'current');
	const runLabel = $derived(
		analysis?.overall_status === 'failed'
			? 'Run again'
			: analysis?.overall_status === 'stale'
				? 'Update analysis'
				: isCurrent
					? 'Refresh sources'
					: 'Run analysis'
	);
	const runProg = activeRunProgress(() => listing.data?.items ?? []);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const running = $derived(
		runProg.running ||
			analysis?.overall_status === 'running' ||
			!!(projectWorkflow.data && !isWorkflowTerminal(projectWorkflow.data.status))
	);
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
		runProg.kind === 'indicator_computation' || runProg.kind === 'report_generation'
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
	const workflowInspectorOpen = $derived(page.url.searchParams.get('panel') === 'workflow');

	function openWorkflowInspector() {
		const url = new URL(page.url);
		url.searchParams.set('panel', 'workflow');
		void goto(url, {
			keepFocus: true,
			noScroll: true,
			state: { ...page.state, workflowInspector: true }
		});
	}

	function closeWorkflowInspector() {
		// A locally opened inspector is a real history entry, so Back closes it.
		// A directly shared `?panel=workflow` URL has no such entry and is cleaned
		// in place instead of unexpectedly navigating away from the project.
		if (page.state.workflowInspector) {
			window.history.back();
			return;
		}
		const url = new URL(page.url);
		url.searchParams.delete('panel');
		replaceState(url, { ...page.state, workflowInspector: false });
	}

	function toggleWorkflowInspector() {
		if (workflowInspectorOpen) closeWorkflowInspector();
		else openWorkflowInspector();
	}
	// One user command finishes the job, and the SERVER finishes it.
	//
	// This page used to own the chain: POST, watch the run, POST again. The
	// comment that stood here said the client was the wrong owner and that
	// closing the tab between the two runs stranded the project half-built with
	// nobody to resume it. That is now fixed rather than described — a workflow
	// owns the sequence, survives this tab, and resumes after an API restart.
	//
	// One poller, not two. The per-project summary query is the single source
	// of truth (reattachment, live progress, durable timeline); a second
	// per-run query returned byte-identical state and its latched id survived
	// project switches — rendering, and cancelling, another project's run.
	const observedWorkflow = $derived(projectWorkflow.data ?? null);
	const activeObservedWorkflow = $derived(
		observedWorkflow && !isWorkflowTerminal(observedWorkflow.status) ? observedWorkflow : null
	);
	// Per-task detail rides a separate query that only exists while the
	// inspector is open — the always-on poll carries counts, not rows.
	const workflowDetail = workflowRunDetailQuery(
		() => observedWorkflow?.workflow_run_id ?? null,
		() => workflowInspectorOpen
	);
	const detailTasksByPhase = $derived(
		new Map((workflowDetail.data?.phases ?? []).map((phase) => [phase.phase_key, phase.tasks ?? []]))
	);
	let cancellingWorkflow = $state(false);
	async function requestWorkflowCancellation() {
		const id = activeObservedWorkflow?.workflow_run_id;
		if (!id || cancellingWorkflow) return;
		cancellingWorkflow = true;
		try {
			const { error } = await cancelWorkflow(id);
			if (error) toast.error(problemMessage(error, 'Could not cancel the analysis.'));
		} finally {
			cancellingWorkflow = false;
		}
	}
	const workflowSteps = $derived(
		(observedWorkflow?.phases ?? []).map((phase) => ({
			key: phase.phase_key,
			label:
				phase.phase_key === 'data_preparation'
					? 'Prepare project data'
					: phase.phase_key === 'indicator_computation'
						? 'Compute indicators'
						: 'Generate report',
			status: phase.status,
			freshness: phase.freshness,
			tasksTotal: phase.tasks_total,
			tasksSucceeded: phase.tasks_succeeded,
			warningCount: phase.warning_count,
			error: phase.error,
			// Rows come from the inspector's detail query; the summary poll
			// deliberately carries none.
			tasks: (detailTasksByPhase.get(phase.phase_key) ?? []).map((task) => ({
				key: task.task_key,
				label: task.node_ref.replaceAll('_', ' ').replaceAll('-', ' '),
				status: task.status,
				kind: task.task_kind,
				attempt: task.current_attempt_number,
				required: task.required,
				error: task.error
			}))
		}))
	);
	const workflowDone = $derived(
		workflowSteps.filter((step) =>
			['succeeded', 'failed', 'cancelled', 'skipped'].includes(step.status)
		).length
	);
	const workflowCurrentStep = $derived(
		workflowSteps.find((step) => ['ready', 'running'].includes(step.status))?.label ?? null
	);
	// The bar describes the complete project lifecycle, not merely the phases
	// selected for the latest run. Recomputing indicators therefore still shows
	// data preparation as its current prerequisite instead of making it disappear.
	const workflowTimelineSteps = $derived.by<WorkflowPhaseView[]>(() => {
		const planned = new Map(workflowSteps.map((step) => [step.key, step]));
		const dataPreparation = planned.get('data_preparation') ?? {
			key: 'data_preparation',
			label: 'Prepare project data',
			status: analysis?.map_layers.status === 'current' ? 'current' : 'not_started',
			freshness: analysis?.map_layers.status
		};
		const indicatorComputation = planned.get('indicator_computation') ?? {
			key: 'indicator_computation',
			label: 'Compute indicators',
			status: analysis?.indicators.status === 'current' ? 'current' : 'blocked',
			freshness: analysis?.indicators.status
		};
		return [
			{
				...dataPreparation,
				action:
					observedWorkflow && !running ? { label: 'Refresh sources', disabled: updating } : null
			},
			{
				...indicatorComputation,
				action:
					observedWorkflow && !running
						? {
								label: 'Recompute indicators',
								disabled: updating || analysis?.map_layers.status !== 'current',
								title:
									analysis?.map_layers.status === 'current'
										? 'Recompute indicators using the current prepared data'
										: 'Prepare project data before computing indicators'
							}
						: null
			},
			planned.get('report_generation') ?? {
				key: 'report_generation',
				label: 'Generate report',
				status: 'unavailable'
			}
		];
	});
	const workflowSummary = $derived(
		activeObservedWorkflow
			? (workflowCurrentStep ?? 'Running')
			: observedWorkflow
				? `Run ${observedWorkflow.status}`
				: 'Not started'
	);

	// What the workflow produced, now visible to every read model — scoped to
	// the keys this POST can actually affect. The unkeyed invalidateQueries()
	// this replaces refetched the entire cache (layer GeoJSON included) and
	// immediately re-fired the workflow pollers it was reacting to.
	function invalidateWorkflowOutputs() {
		const pid = projectStore.id;
		if (!pid) return;
		for (const key of [
			queryKeys.analysisState(pid),
			queryKeys.layers(pid),
			queryKeys.layerGeojsonForProject(pid),
			queryKeys.projectIndicators(pid),
			queryKeys.resultValuesForProject(pid),
			queryKeys.projectAssets(pid),
			queryKeys.projectWorkflowState(pid)
		]) {
			void qc.invalidateQueries({ queryKey: key });
		}
	}

	// Announce only transitions this tab actually watched: a run adopted while
	// non-terminal, later observed terminal. Keyed by run id, so a mount onto
	// last week's finished workflow stays silent and a second run re-arms.
	let watchedRunId: string | null = null;
	$effect(() => {
		const wf = projectWorkflow.data;
		if (!wf) return;
		if (!isWorkflowTerminal(wf.status)) {
			watchedRunId = wf.workflow_run_id;
			return;
		}
		if (watchedRunId !== wf.workflow_run_id) return;
		watchedRunId = null;
		if (wf.status === 'succeeded') toast.success('Analysis finished.');
		else if (wf.status === 'failed') toast.error(wf.error ?? 'The analysis failed.');
		else if (wf.status === 'cancelled') toast.info('Analysis cancelled.');
		invalidateWorkflowOutputs();
	});

	async function launchWorkflow(body: WorkflowStartRequest = {}) {
		if (updating) return;
		updating = true;
		try {
			const { data, error } = await startWorkflow(projectStore.id, body);
			if (error || !data) {
				toast.error(problemMessage(error, 'Could not start the analysis.'));
				return;
			}
			const started = data as { workflow_run_id: string; status: string };
			if (!started.workflow_run_id) {
				toast.success('Everything is already up to date.');
				return;
			}
			// Adopt the new run now rather than at the idle poll cadence.
			void qc.invalidateQueries({
				queryKey: queryKeys.projectWorkflowState(projectStore.id)
			});
		} finally {
			updating = false;
		}
	}

	async function updateAnalysis() {
		// One request. The server decides which phases follow and keeps going even
		// if this tab closes. Refreshing deliberately starts with data preparation
		// and includes every implemented descendant.
		await launchWorkflow(
			isCurrent
				? {
						scope: 'through_descendants',
						start_phase: 'data_preparation',
						target_phase: 'indicator_computation',
						force: true,
						// The cache bust the button's name promises: pull the
						// latest upstream OSM/GTFS/population snapshots.
						refresh: true
					}
				: {}
		);
	}

	async function rerunPhase(phaseKey: 'data_preparation' | 'indicator_computation') {
		if (phaseKey === 'data_preparation') {
			// Identical to "Refresh sources" above — one name, one request.
			await launchWorkflow({
				scope: 'through_descendants',
				start_phase: phaseKey,
				target_phase: 'indicator_computation',
				force: true,
				refresh: true
			});
			return;
		}
		await launchWorkflow({
			scope: 'phase_only',
			start_phase: phaseKey,
			target_phase: phaseKey,
			force: true
		});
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

	// The single prop every panel receives. GETTERS, not a snapshot: each access
	// re-reads the `$derived` above, so panels stay reactive without this file
	// having to own or duplicate their state. Adding a field here is how a future
	// panel gets new data — no existing panel's signature changes.
	const workspace: AnalysisWorkspace = {
		get projectId() {
			return projectStore.id;
		},
		get catalogGroups() {
			return catalogGroups;
		},
		get selectedFamilyKey() {
			return currentFamily?.key ?? null;
		},
		get grainOptions() {
			return currentFamily?.options ?? [];
		},
		get selectedItem() {
			return selectedItem;
		},
		get live() {
			return live;
		},
		selectFamily,
		selectGrain,
		get metricLabel() {
			return metricLabel;
		},
		get metricUnit() {
			return metricUnit;
		},
		get metricCaption() {
			return metricCaption;
		},
		get isRegion() {
			return isRegion;
		},
		get regionValue() {
			return regionValue;
		},
		get regionLoading() {
			return regionLoadingState;
		},
		get metricLoading() {
			return metricLoading;
		},
		get values() {
			return values;
		},
		get scale() {
			return scale;
		},
		get selection() {
			return selection;
		},
		get layers() {
			return layers;
		}
	};
</script>

<svelte:head><title>GHSCI — Analysis</title></svelte:head>

{#snippet pageActions()}
	{#if running}
		<div class="flex items-center gap-2">
			<RunIndicator
				label={activeObservedWorkflow ? 'Running analysis' : activeRun.label}
				done={activeObservedWorkflow ? workflowDone : runProg.count}
				total={activeObservedWorkflow ? workflowSteps.length : runProg.total}
			/>
			{#if activeObservedWorkflow}
				<Button
					variant="outline"
					size="sm"
					disabled={cancellingWorkflow}
					onclick={requestWorkflowCancellation}>Cancel</Button
				>
			{/if}
		</div>
	{:else}
		<span data-tour="analysis-run" class="contents">
			<Button class="gap-2" onclick={updateAnalysis} disabled={updating}>
				<Play class="size-4" />
				{runLabel}
			</Button>
		</span>
	{/if}
{/snippet}

<div class="flex h-full min-h-0 flex-col">
	<WorkflowStatusBar
		title="Project workflow"
		phases={workflowTimelineSteps}
		detailsOpen={workflowInspectorOpen}
		onDetailsToggle={toggleWorkflowInspector}
	/>

	<div class="relative flex min-h-0 flex-1 overflow-hidden">
		<div class="relative min-h-0 min-w-0 flex-1" data-tour="analysis-map">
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
						steps={activeObservedWorkflow ? workflowSteps : steps}
						phaseLabel={activeObservedWorkflow ? 'Server-owned workflow' : phaseLabel}
						currentStep={activeObservedWorkflow ? workflowCurrentStep : currentStep}
						done={activeObservedWorkflow ? workflowDone : runProg.count}
						total={activeObservedWorkflow ? workflowSteps.length : runProg.total}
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
		<WorkflowInspector
			open={workflowInspectorOpen}
			title="Project workflow"
			summary={workflowSummary}
			phases={workflowTimelineSteps}
			busy={updating}
			onClose={closeWorkflowInspector}
			onPhaseAction={(phaseKey) => {
				if (phaseKey === 'data_preparation' || phaseKey === 'indicator_computation') {
					return rerunPhase(phaseKey);
				}
			}}
		/>
	</div>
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
			<AnalysisRail {workspace} />

			<div class="relative min-h-0 w-full min-w-0 flex-1">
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
