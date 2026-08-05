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
	import { page } from '$app/state';
	import {
		analysisStateQuery,
		outputIsSettled,
		resultsAvailable,
		resultsSettled
	} from '$lib/api/analysis';
	import { api } from '$lib/api/client';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { isViewableResultItem, projectIndicatorsQuery } from '$lib/api/indicators';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { layerGeojsonQuery, layersManifestQuery } from '$lib/api/layers';
	import type { MetricFamily } from '$lib/api/metrics';
	import { catalogMetricsQuery } from '$lib/api/metrics';
	import { regionPreviewQuery } from '$lib/api/queries';
	import { queryKeys } from '$lib/api/queryKeys';
	import { resultValuesQuery } from '$lib/api/results';
	import { problemMessage } from '$lib/api/submit';
	import {
		cancelWorkflow,
		isWorkflowTerminal,
		projectWorkflowStateQuery,
		startWorkflow,
		workflowRunDetailQuery,
		type WorkflowStartRequest
	} from '$lib/api/workflow';
	import { HeldFrame } from '$lib/async/heldFrame.svelte';
	import { choroplethScale } from '$lib/choropleth';
	import AnalysisRail from '$lib/components/analysis/AnalysisRail.svelte';
	import RunFailure from '$lib/components/analysis/RunFailure.svelte';
	import GraduatedLegend from '$lib/components/explore/GraduatedLegend.svelte';
	import { paletteRamp } from '$lib/components/explore/palettes';
	import { groupByMetricFamily } from '$lib/components/indicators/logical';
	import { aoiBounds } from '$lib/components/map/aoi';
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import WorkflowInspector from '$lib/components/workflow/WorkflowInspector.svelte';
	import WorkflowStatusBar from '$lib/components/workflow/WorkflowStatusBar.svelte';
	import type { WorkflowBarAction, WorkflowPhaseView } from '$lib/components/workflow/model';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '$lib/onboarding/tourAnchors';
	import { regionPreviewable } from '$lib/region/previewable';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';
	import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { activePhase } from '$lib/workflow/phase';
	import { datasetName, phaseName, sentenceCase } from '$lib/workflow/vocabulary';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';

	const projectId = () => projectStore.id;
	const manifest = layersManifestQuery(projectId);
	const listing = projectIndicatorsQuery(projectId);
	const metricsQuery = catalogMetricsQuery();
	const analysisState = analysisStateQuery(projectId);

	const m = $derived(manifest.data);
	const gridLayer = $derived(
		m?.layers.find((l) => l.type_slug === 'grid_cell' && l.choropleth_attribute) ?? null
	);
	// `pipeline_running` is part of readiness, not just `has_data`: during a rebuild
	// the manifest still serves the PREVIOUS generation's layers (they are file- and
	// tile-backed), but every per-layer GeoJSON read 409s because a subprocess holds
	// the project DB. Without this the map would trade an empty surface for a wall of
	// failed requests.
	const ready = $derived(!!m?.has_data && !!gridLayer && !m?.pipeline_running);
	const analysis = $derived(analysisState.data);

	// Only a SETTLED generation is painted or offered for selection. Availability
	// (which also admits `running`) is the wrong test here: the catalog listing is a
	// per-slug frontier of committed result sets, not the published phase output, so
	// mid-replacement it mixes the old generation with the new one.
	const indicatorResultsSettled = $derived(resultsSettled(listing.data?.items ?? [], analysis));
	const settledIndicatorItems = $derived(
		indicatorResultsSettled ? (listing.data?.items ?? []) : []
	);
	// The weaker question — does a generation exist at all, even one being replaced.
	// Used ONLY to decide whether the user's selection still means anything.
	const indicatorResultsAvailable = $derived(resultsAvailable(listing.data?.items ?? [], analysis));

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
	// The indicator surface's own visibility — session-only, deliberately unlike the
	// input layers above. Hiding it is a "look underneath for a moment" gesture, and
	// a project that reopened days later with a blank map and a selected indicator
	// would read as a broken run, not as a remembered preference.
	let indicatorVisible = $state(true);
	// With a `region` entry in the manifest, the Input layers checkbox is the ONE
	// control over the boundary — on by default (seeded above), and off means off.
	// The map's stand-in boundary is for a project that has no entry to toggle yet.
	const regionInManifest = $derived((m?.layers ?? []).some((l) => l.type_slug === 'region'));

	// One label table, shared with every other run affordance in the app.
	// `current` used to read "Re-run analysis", which the reconciler REFUSES to
	// honour — `_NO_LAUNCH_STATUS = {current, incomplete}` (routes/analysis.py:40)
	// returns `run_id: null`. The button was a guaranteed no-op.
	//
	// `current` means the configuration has not changed; it does not mean upstream
	// data has not changed. A full re-run refreshes data preparation and continues
	// through every implemented descendant.
	const isCurrent = $derived(analysis?.overall_status === 'current');
	const runLabel = $derived(
		analysis?.overall_status === 'failed'
			? 'Run again'
			: analysis?.overall_status === 'stale'
				? 'Update analysis'
				: isCurrent
					? 'Re-run workflow'
					: 'Run analysis'
	);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const running = $derived(
		analysis?.overall_status === 'running' ||
			!!(projectWorkflow.data && !isWorkflowTerminal(projectWorkflow.data.status))
	);
	// The catalog keeps its rows while indicators are being replaced — they read
	// "computing" instead of vanishing, so the user keeps the list and their place in
	// it. Only the OUTPUT is withheld, never the object that selects it.
	//
	// Gated on the INDICATORS component, not on `running`: a report_generation phase
	// is also "running" and has nothing to do with the catalog — blanking it then
	// would hide a perfectly settled results view.
	const recomputing = $derived(running && !outputIsSettled(analysis?.indicators));
	const qc = useQueryClient();

	// A failed run explains itself here rather than on a page the user has to find.
	//
	// The BANNER is driven by the verdict, not by the run id: a failure with no id
	// to inspect is still a failure the user has to be told about, and hiding it
	// would leave an empty map with no explanation at all. The id only gates the
	// deep diagnostics below.
	const analysisFailed = $derived(analysis?.overall_status === 'failed');
	// The component id is the failed phase's run id, which the diagnostics endpoint
	// dual-reads from the control plane.
	const failedRunId = $derived(
		!analysisFailed
			? null
			: analysis?.map_layers.status === 'failed'
				? (analysis.map_layers.run_id ?? null)
				: (analysis?.indicators.run_id ?? null)
	);
	// Where "Run again" restarts from after a failure.
	//
	// It cannot be `required`: that scope picks phases by FRESHNESS, which the
	// server derives from PUBLISHED outputs — and a failed attempt publishes
	// nothing, so the previous generation stays `current`, the plan comes back
	// empty, and the button no-ops over a visibly broken workflow. So a failure
	// forces, and names where to start.
	//
	// Start at the failed phase, EXCEPT when data preparation is itself not
	// current — the server rejects a start_phase whose prerequisites are stale
	// (`assert_prerequisites_current`), so that case has to begin one phase back.
	const rerunStartPhase = $derived(
		!analysisFailed
			? null
			: analysis?.map_layers.status !== 'current'
				? 'data_preparation'
				: 'indicator_computation'
	);
	// Dismissing the failure banner hides THAT failure, not failures in general:
	// the key is the failed run, so the next failed run shows the banner again.
	// A failure with no run id collapses onto one sentinel key — dismissing it
	// hides the banner until some other run fails.
	let dismissedFailure = $state<string | null>(null);
	const failureKey = $derived(failedRunId ?? 'no-run-id');
	const showFailureBanner = $derived(analysisFailed && dismissedFailure !== failureKey);
	let rebuilding = $state(false);
	async function rebuildProjectData() {
		if (!projectStore.id) return;
		rebuilding = true;
		try {
			const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
				params: { path: { project_id: projectStore.id } }
			});
			if (error) {
				toast.error(problemMessage(error, 'Could not reset the project data.'));
				return;
			}
			await qc.invalidateQueries({ queryKey: queryKeys.layersAll() });
			await updateAnalysis();
		} finally {
			rebuilding = false;
		}
	}

	// Rows come from the FULL listing so the catalog keeps its shape — and the user
	// keeps their place in it — in every state. `groupByMetricFamily` DROPS a family
	// whose grains aren't in the items it is given, so feeding it the settled subset
	// would empty the whole panel the moment a generation started being replaced.
	//
	// Selectability is a separate question, and it is decided here rather than in the
	// panel: when nothing is settled, every row is marked uncomputed, so a row can
	// never offer a selection that would paint a half-replaced generation.
	const catalogItems = $derived(
		indicatorResultsSettled
			? (listing.data?.items ?? [])
			: (listing.data?.items ?? []).map((it) => ({ ...it, computed: false }))
	);
	const catalogGroups = $derived(groupByMetricFamily(metricsQuery.data?.items ?? [], catalogItems));

	let updating = $state(false);
	const workflowInspectorOpen = $derived(page.url.searchParams.get('panel') === 'workflow');

	// Opening is a real history entry, so Back closes the inspector. Guarded on the
	// current state: "View diagnostics" on the failure banner sits over the map and
	// stays clickable while the panel is open, and re-opening an open panel used to
	// push a SECOND `panel=workflow` entry.
	function openWorkflowInspector() {
		if (workflowInspectorOpen) return;
		const url = new URL(page.url);
		url.searchParams.set('panel', 'workflow');
		void goto(url, { keepFocus: true, noScroll: true });
	}

	function closeWorkflowInspector() {
		// `goto`, NOT `replaceState`. Shallow routing's replaceState writes the address
		// bar and `page.state` and leaves `page.url` on the router's last navigation
		// (SvelteKit client.js) — and `page.url` is what `workflowInspectorOpen` reads,
		// so closing updated the URL in the bar while the panel stayed open. That is
		// what made Hide details, the ✕ and Escape (one handler, one bug) look dead.
		// Nor does it press Back: Back was a bet that the previous entry carries no
		// `panel=workflow`, and it lost whenever a second push slipped in.
		// `replaceState: true` keeps the closed panel off the history stack, so Back
		// still leaves the page rather than replaying the open one.
		const url = new URL(page.url);
		url.searchParams.delete('panel');
		void goto(url, { keepFocus: true, noScroll: true, replaceState: true });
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
		new Map(
			(workflowDetail.data?.phases ?? []).map((phase) => [phase.phase_key, phase.tasks ?? []])
		)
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
	// A phase with no row in the observed workflow still has to say something. Only
	// its EXECUTION status is synthesised here — its freshness is passed through
	// untouched, and `phaseState` in the workflow model picks which of the two the
	// row shows. The predecessor of this pair also rewrote freshness into
	// run-status words so one label table could serve both axes; that translation
	// is gone.
	function componentPhaseStatus(status: string | undefined, blocked = false): string {
		if (status === 'running') return 'running';
		if (status === 'failed') return 'failed';
		return blocked ? 'blocked' : 'not_started';
	}

	// An indicator task addresses itself by slug, and the catalog this page already
	// holds is the only place the human name lives — `sp_distance_fresh_food_market_m`
	// is not something sentence case can rescue. Loaders have no such registry, so
	// their integration role carries the name instead.
	const indicatorNames = $derived(
		new Map((listing.data?.items ?? []).map((item) => [item.slug, item.name]))
	);
	function taskName(kind: string, nodeRef: string): string {
		if (kind === 'indicator_compute') return indicatorNames.get(nodeRef) ?? sentenceCase(nodeRef);
		return datasetName(nodeRef);
	}

	const workflowSteps = $derived(
		(observedWorkflow?.phases ?? []).map((phase) => ({
			key: phase.phase_key,
			label: phaseName(phase.phase_key),
			status: phase.status,
			freshness: phase.freshness,
			tasksTotal: phase.tasks_total,
			tasksSucceeded: phase.tasks_succeeded,
			warningCount: phase.warning_count,
			error: phase.error,
			startedAt: phase.started_at,
			completedAt: phase.completed_at,
			// Rows come from the inspector's detail query; the summary poll
			// deliberately carries none.
			tasks: (detailTasksByPhase.get(phase.phase_key) ?? []).map((task) => ({
				key: task.task_key,
				label: taskName(task.task_kind, task.node_ref),
				status: task.status,
				kind: task.task_kind,
				attempt: task.current_attempt_number,
				startedAt: task.started_at,
				completedAt: task.completed_at,
				error: task.error
			}))
		}))
	);
	const workflowCurrentPhase = $derived(activePhase(observedWorkflow?.phases ?? []));
	const workflowCurrentStepKey = $derived(workflowCurrentPhase?.phase_key ?? null);
	const workflowCurrentStep = $derived(
		workflowSteps.find((step) => step.key === workflowCurrentStepKey)?.label ?? null
	);
	// The bar describes the complete project lifecycle, not merely the phases
	// selected for the latest run. Recomputing indicators therefore still shows
	// data preparation as its current prerequisite instead of making it disappear.
	const workflowTimelineSteps = $derived.by<WorkflowPhaseView[]>(() => {
		const planned = new Map(workflowSteps.map((step) => [step.key, step]));
		const dataPreparation = planned.get('data_preparation') ?? {
			key: 'data_preparation',
			label: phaseName('data_preparation'),
			status: componentPhaseStatus(analysis?.map_layers.status),
			freshness: analysis?.map_layers.status
		};
		const indicatorComputation = planned.get('indicator_computation') ?? {
			key: 'indicator_computation',
			label: phaseName('indicator_computation'),
			status: componentPhaseStatus(
				analysis?.indicators.status,
				analysis?.map_layers.status !== 'current'
			),
			freshness: analysis?.indicators.status
		};
		const reportGeneration = planned.get('report_generation') ?? {
			key: 'report_generation',
			label: phaseName('report_generation'),
			// `unavailable` is a FRESHNESS verdict — the phase is not implemented, so
			// there is no output to have. It sat in `status` (a run-status slot) and
			// only read correctly because `phaseState` mislabelled the fallback from
			// the freshness table; fixing that there would have turned this into a raw
			// enum. It belongs on the axis that owns the word.
			status: 'not_started',
			freshness: 'unavailable'
		};
		return [
			{
				...dataPreparation,
				action: {
					label: 'Run data preparation',
					disabled: updating || running,
					title: 'Run only data preparation; downstream outputs will be invalidated'
				}
			},
			{
				...indicatorComputation,
				action: {
					label: 'Run indicator computation',
					disabled: updating || running || analysis?.map_layers.status !== 'current',
					title:
						analysis?.map_layers.status === 'current'
							? 'Run only indicator computation; the report will be invalidated'
							: 'Complete data preparation before computing indicators'
				}
			},
			{
				...reportGeneration,
				action: {
					label: 'Run report generation',
					disabled:
						updating ||
						running ||
						reportGeneration.status === 'unavailable' ||
						analysis?.indicators.status !== 'current',
					title:
						reportGeneration.status === 'unavailable'
							? 'Report generation is not implemented in this version'
							: analysis?.indicators.status === 'current'
								? 'Run only report generation'
								: 'Compute indicators before generating a report'
				}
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
	const workflowBarAction = $derived<WorkflowBarAction | null>(
		running
			? activeObservedWorkflow
				? {
						label: cancellingWorkflow ? 'Cancelling…' : 'Cancel',
						kind: 'cancel',
						disabled: cancellingWorkflow
					}
				: null
			: { label: runLabel, kind: 'run', disabled: updating }
	);

	async function handleWorkflowBarAction() {
		if (workflowBarAction?.kind === 'cancel') await requestWorkflowCancellation();
		else await updateAnalysis();
	}

	// What the workflow produced, now visible to every read model — scoped to
	// the keys this POST can actually affect. The unkeyed invalidateQueries()
	// this replaces refetched the entire cache (layer GeoJSON included) and
	// immediately re-fired the workflow pollers it was reacting to.
	//
	// Two keys are deliberately ABSENT, because content-addressed data needs no
	// invalidation — asking for it again is the only thing invalidation could buy,
	// and both already answer that by changing identity:
	//   - result values are keyed by `result_set_id`, and a recompute mints a NEW
	//     id, so invalidating could only refetch immutable superseded bodies;
	//   - layer geometry is served from a tile URL carrying `?v=<build version>`,
	//     so a new generation IS a new URL. Invalidating the prefix instead
	//     refetched every cached layer of the project on any terminal transition.
	function invalidateWorkflowOutputs() {
		const pid = projectStore.id;
		if (!pid) return;
		for (const key of [
			queryKeys.analysisState(pid),
			queryKeys.layers(pid),
			queryKeys.projectIndicators(pid),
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
		else if (wf.status === 'failed')
			toast.error('Analysis stopped. Review diagnostics for the safe next step.');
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
				// Report what the server actually decided. This used to claim
				// "Everything is already up to date", which is a project-wide verdict
				// inferred from one empty plan — and it read as a success toast over a
				// failed workflow, because freshness and run history can disagree.
				toast.info('Nothing to run — every selected phase is already current.');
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
		if (rerunStartPhase) {
			// No `refresh`: a retry after a crash wants the same inputs again, not a
			// re-download of every upstream source. "Re-run workflow" is the button
			// that promises fresh sources.
			await launchWorkflow({
				scope: 'through_descendants',
				start_phase: rerunStartPhase,
				target_phase: 'report_generation',
				force: true
			});
			return;
		}
		await launchWorkflow(
			isCurrent
				? {
						scope: 'through_descendants',
						start_phase: 'data_preparation',
						target_phase: 'report_generation',
						force: true,
						// The cache bust the button's name promises: pull the
						// latest upstream OSM/GTFS/population snapshots.
						refresh: true
					}
				: {}
		);
	}

	async function rerunPhase(phaseKey: string) {
		await launchWorkflow({
			scope: 'phase_only',
			start_phase: phaseKey,
			target_phase: phaseKey,
			force: true,
			// A data-preparation restart must re-fetch declared sources. Publication
			// invalidates every descendant, but phase_only does not run them.
			refresh: phaseKey === 'data_preparation'
		});
	}

	// The map↔chart link + metric selection. Reset when the open project changes.
	const selection = new ResultsSelection();
	// The on-screen frame: the last fully-loaded (metric + geometry + values) snapshot,
	// swapped atomically — one mechanism for every transition (see the sync effect below).
	// No geometry: the map reads it from the grain's immutable tile archive, which is
	// the same bytes for every metric of that grain. Only the values are per-metric,
	// so only the values need to swap atomically with the label and the scale.
	type ResultFrame = {
		item: IndicatorListItem;
		grain: 'grid_cell' | 'sample_point';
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
	// Two different questions, deliberately two different tests.
	//
	// Does a generation still EXIST? If not, the selected slug points at nothing and
	// has to go. Being momentarily REPLACED is not that case: the slug stays
	// meaningful, and the auto-select effect below re-points it at the new result set
	// once the phase publishes — so the user gets their own metric back on fresh
	// values instead of being dumped on the default one.
	$effect(() => {
		if (!indicatorResultsAvailable) selection.clear();
	});
	// Is it safe to PAINT? A frame from a generation being replaced stops being shown
	// at once. HeldFrame exists to survive a metric switch, not a recompute.
	$effect(() => {
		if (!indicatorResultsSettled) view.reset();
	});

	// The map workspace selects only spatial surfaces. Region-grain results belong
	// in a catalog/report context; the city summary below is derived consistently
	// from the selected grid or point surface.
	const viewableItems = $derived(
		settledIndicatorItems.filter(
			(item) =>
				isViewableResultItem(item) &&
				(item.result_grain === 'grid_cell' || item.result_grain === 'sample_point')
		)
	);
	const itemBySlug = $derived(new Map(viewableItems.map((it) => [it.slug, it])));

	// Collapse the catalog's per-grain slugs into ONE entry per metric — "access to
	// open space" is one indicator viewed at sample_point / grid_cell —
	// keeping only the grains that have a computed result. The family structure comes
	// from the backend /catalog/metrics projection. A family is offered only if it
	// has a MAP grain (grid_cell/sample_point). Region-only metrics stay in the rich
	// catalog/report surfaces rather than becoming a non-map option here.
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
					.filter((g) => g.grain === 'grid_cell' || g.grain === 'sample_point')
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

	// The manifest entry for the painted grain — where the map gets its tile URLs and
	// zoom range. Geometry is no longer fetched here at all: it is the same immutable
	// archive the input layers read, so switching metric costs one values request and
	// switching grain costs whatever tiles the viewport needs.
	const grainLayer = $derived(m?.layers.find((l) => l.type_slug === paintedGrain) ?? null);

	// The map frames the UNBUFFERED analysis region. Derive its bounds from the
	// same `region` GeoJSON the AOI layer draws (shared TanStack key → one fetch),
	// filtered to the real boundary (no buffer halo on Results).
	const regionLayer = layerGeojsonQuery(
		projectId,
		() => 'region',
		() => ready
	);
	// Before the first run — and during any rebuild — there is no `region` layer to
	// frame or draw. The project's DRAFT region has a preview that needs no project
	// DB, and it is the same query (and cache entry) the Region editor and the
	// project home already use, so this is usually a hit.
	const draftRegion = $derived(projectStore.config?.region ?? null);
	const regionPreviewEnabled = $derived(regionPreviewable(draftRegion));
	const regionPreview = regionPreviewQuery(() => (regionPreviewEnabled ? draftRegion : null));
	const regionPreviewGeometry = $derived(
		(regionPreview.data?.geometry_geojson as GeoJSON.Geometry | null | undefined) ?? null
	);
	// The generated bbox type is `number[]`; the API always returns four ordinates.
	// Buffered footprint: the map DRAWS the acquisition halo (AoiLayer's default), and
	// framing follows depiction — at city scale 1600 m overruns the 40 px fit padding,
	// so framing the bare boundary would clip the very ring we just turned on.
	const regionBounds = $derived(
		aoiBounds(regionLayer.data, true) ??
			(regionPreview.data?.bbox as [number, number, number, number] | undefined) ??
			null
	);
	// ⚠ `loading` means "a framing target is still in flight", NOT "a query is
	// pending". A DISABLED TanStack query reports `isPending` forever, and MapCamera
	// never reveals with no bounds and loading true — which would leave the curtain
	// over the map for an entire data-preparation run. Not `isFetching` either: it
	// reads false for a tick before the observer starts, revealing the world view.
	const regionBoundsLoading = $derived(
		(ready && regionLayer.isPending) || (regionPreviewEnabled && regionPreview.isPending)
	);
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

	$effect(() => {
		const rsid = selection.selectedResultSetId;
		const ready = !!selectedItem && valuesQuery.data?.result_set_id === rsid;
		view.sync(rsid, ready, () => ({
			item: selectedItem!,
			grain,
			valueById: finiteValues(valuesQuery.data!.values)
		}));
	});

	// Map + legend + scale read the COMMITTED frame, so they're always a coherent unit
	// and swap together; the panel title + picker show the pending selection.
	const frame = $derived(view.current);

	// Below one person per km² a population cell is empty by any reading. The grid is
	// modelled, so unpopulated ground comes back either as an exact 0 (13% of Turin's
	// cells) or as interpolation dust — 0.0008 people/km² over a ~78 m cell is eight
	// millionths of a person — and painting either makes the whole region read as
	// inhabited. Deliberately NOT "one whole person per cell" (~166 people/km² at this
	// grid): that hides a third of the map, including places people actually live.
	const EMPTY_DENSITY = 1;
	const metricLoading = $derived(view.isLoading);
	const switching = $derived(view.isStale);
	// The floor the painted frame treats as empty, in the metric's own units. ONE
	// derivation feeds both the paint and the classification below — if they drifted,
	// the legend would describe cells the map does not draw.
	const emptyBelow = $derived(frame?.item.slug === 'population_per_sqkm' ? EMPTY_DENSITY : null);
	// Classify what is PAINTED, not what was returned. Hidden cells used to shape the
	// breaks they were then excluded from: Turin's 13% empty grid cells dragged the
	// first quantile-7 break down to 0.18 people/km², so the bottom colour class
	// described ground the map never draws and the populated range had six classes to
	// share, not seven. Breaks over the painted values instead —
	// [38.6, 301, 1269, 4441, 10799, 20551] rather than
	// [0.18, 43, 442, 2164, 7901, 18504]. Same class count; one more usable class,
	// and the low end separates. It also un-spikes the distribution chart and starts
	// the legend at the first value the map actually shows.
	const values = $derived(
		frame ? Object.values(frame.valueById).filter((v) => emptyBelow == null || v >= emptyBelow) : []
	);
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
		get selectedItem() {
			return selectedItem;
		},
		get recomputing() {
			return recomputing;
		},
		selectFamily,
		get indicatorVisible() {
			return indicatorVisible;
		},
		setIndicatorVisible: (value: boolean) => (indicatorVisible = value),
		get metricLabel() {
			return metricLabel;
		},
		get metricUnit() {
			return metricUnit;
		},
		get metricCaption() {
			return metricCaption;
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

<div class="flex h-full min-h-0 flex-col">
	<WorkflowStatusBar
		title="Project workflow"
		phases={workflowTimelineSteps}
		action={workflowBarAction}
		detailsOpen={workflowInspectorOpen}
		onDetailsToggle={toggleWorkflowInspector}
		onAction={handleWorkflowBarAction}
		onPhaseAction={rerunPhase}
	/>

	<div class="relative flex min-h-0 flex-1 overflow-hidden">
		<div class="relative min-h-0 min-w-0 flex-1">
			{#if !projectStore.id}
				<!-- redirecting to the selector -->
			{:else if manifest.isPending || listing.isPending || analysisState.isPending}
				<LoadingState message="Loading results…" />
			{:else if manifest.isError}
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
			open={workflowInspectorOpen}
			title="Project workflow"
			summary={workflowSummary}
			phases={workflowTimelineSteps}
			busy={updating}
			onClose={closeWorkflowInspector}
			onPhaseAction={rerunPhase}
		>
			<!-- Diagnostics dock into the SAME inspector rather than opening a second
				 destination. The inspector stays presentational — it never learns about
				 projects, run ids or retry handlers; the page owns all of that. -->
			{#if failedRunId}
				<RunFailure
					projectId={projectStore.id}
					runId={failedRunId}
					fallbackError={m?.last_run?.error ?? null}
					onRetry={updateAnalysis}
					onRebuild={rebuildProjectData}
					{rebuilding}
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
			<AnalysisRail {workspace} />

			<div
				class="relative min-h-0 w-full min-w-0 flex-1"
				data-tour={TOUR_ANCHORS.map}
				{...{ [TOUR_RESULTS_ATTR]: viewableItems.length > 0 }}
			>
				<!-- A failure explains itself WITHOUT taking the surface: the map keeps
					 working while the banner names what broke and routes to the full
					 diagnostics in the inspector. InlineMessage sets role/aria-live itself,
					 which is what replaces the `role="alert"` that RunFailure used to carry
					 when it owned the page. -->
				{#if showFailureBanner}
					<!-- bg-card under the message is load-bearing: InlineMessage's own fill is
						 a 10% tint, which is legible on a card and unreadable over a basemap.
						 The opaque layer gives the tint something to composite against. -->
					<div class="bg-card absolute inset-x-3 top-3 z-10 rounded-lg shadow-lg">
						<InlineMessage
							variant="error"
							title="Analysis stopped"
							description="The latest run did not finish. Open diagnostics to see the cause and the safe recovery action."
							actionLabel="View diagnostics"
							onAction={openWorkflowInspector}
							onDismiss={() => (dismissedFailure = failureKey)}
						/>
					</div>
				{/if}
				<ResultsMap
					projectId={projectStore.id}
					{grainLayer}
					valueById={frame?.valueById ?? {}}
					{scale}
					grain={paintedGrain}
					hideBelowValue={emptyBelow}
					metricLabel={paintedLabel}
					metricUnit={paintedUnit}
					pending={switching}
					{regionBounds}
					regionLoading={regionBoundsLoading}
					regionFetchable={ready}
					regionFallback={!regionInManifest}
					regionFallbackGeometry={regionPreviewGeometry}
					{selection}
					visible={indicatorVisible}
					manifestLayers={activeLayers}
					manifestVersion={m?.version ?? null}
				/>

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
				<!-- Floating legend over the map (Felt/Kepler style); non-interactive so it
						 never steals map drags. Shown only when a frame is painted; describes that
						 committed frame (paintedLabel) and dims in sync with the map while a newer
						 metric is loading. Goes with the surface when it is hidden — a colour
						 ramp keyed to nothing on screen is worse than no legend. -->
				{#if frame && indicatorVisible}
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
