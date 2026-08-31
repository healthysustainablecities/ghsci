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
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { layerGeojsonQuery, layersManifestQuery } from '$lib/api/layers';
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
	import { choroplethScale, fixedScaleFor, scaleNote } from '$lib/choropleth';
	import { overviewNoteKind } from '$lib/choropleth/overviewNote';
	import AnalysisRail from '$lib/components/analysis/AnalysisRail.svelte';
	import { RenderFailure } from '$lib/components/ui/render-failure';
	import * as msg from '$lib/paraglide/messages';
	import { buildPickableMetrics } from '$lib/components/analysis/indicatorModel';
	import type { ValueColumns } from '$lib/api/valuesTransport';
	import RunFailure from '$lib/components/analysis/RunFailure.svelte';
	import { buildAnalysisWorkflowView } from '$lib/components/analysis/workflowModel';
	import GraduatedLegend from '$lib/components/layers/GraduatedLegend.svelte';
	import { paletteRamp } from '$lib/components/layers/palettes';
	import { aoiBounds } from '$lib/components/map/aoi';
	import ResultsMap from '$lib/components/results/ResultsMap.svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import WorkflowInspector from '$lib/components/workflow/WorkflowInspector.svelte';
	import WorkflowStatusBar from '$lib/components/workflow/WorkflowStatusBar.svelte';
	import type { WorkflowBarAction } from '$lib/components/workflow/model';
	import { projectPath } from '$lib/nav/paths';
	import { TOUR_ANCHORS, TOUR_RESULTS_ATTR } from '$lib/onboarding/tourAnchors';
	import { regionPreviewable } from '$lib/region/previewable';
	import { getProjectReadiness } from '$lib/settings/readiness';
	import type { AnalysisWorkspace } from '$lib/analysis/workspace';
	import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { runCommandLabel } from '$lib/workflow/vocabulary';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { untrack } from 'svelte';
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

	// One label table, shared with every other run affordance in the app — now
	// actually shared, in `$lib/workflow/vocabulary`. It used to be this chain, and
	// the comment claiming otherwise is how the Overview drifted to "Run the
	// analysis" / "Update the analysis" and how `incomplete` ended up called an
	// update there and a first run here.
	const isCurrent = $derived(analysis?.overall_status === 'current');
	const runLabel = $derived(runCommandLabel(analysis?.overall_status));
	// `undefined` is "not answered yet", not a verdict — the same distinction the
	// Overview draws. Every other reading of `analysis` here (`isCurrent`,
	// `analysisFailed`, `running`) collapses unanswered into "no", which is right
	// for rendering and wrong for deciding which workflow to launch.
	const stateKnown = $derived(analysis !== undefined);
	// Reachable incomplete — by deep link, by bookmark, by the top bar's run badge —
	// and the run control did not know it: the button was enabled and the request
	// went out for the backend to reject. Pure and synchronous over the draft, so
	// this costs no query and cannot lag the config the user just edited.
	const readiness = $derived(getProjectReadiness(projectStore.config));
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
			: (analysis?.last_failed_phase_run_id ??
					(analysis?.map_layers.status === 'failed'
						? (analysis.map_layers.run_id ?? null)
						: (analysis?.indicators.run_id ?? null)))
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
			: (analysis?.last_failed_phase ??
					(analysis?.map_layers.status !== 'current'
						? 'data_preparation'
						: 'indicator_computation'))
	);
	// Dismissing the failure banner hides THAT failure, not failures in general:
	// the key is the failed run, so the next failed run shows the banner again.
	// A failure with no run id collapses onto one sentinel key — dismissing it
	// hides the banner until some other run fails.
	let dismissedFailure = $state<string | null>(null);
	const failureKey = $derived(failedRunId ?? 'no-run-id');
	const showFailureBanner = $derived(analysisFailed && dismissedFailure !== failureKey);
	// A run the host cannot start yet. The server sets this only while a phase is
	// queued for capacity, so it clears itself the moment the run is admitted —
	// there is nothing to dismiss and no key to remember. Not an error: nothing
	// has failed, and the run resumes on its own once the box has room.
	const capacityWait = $derived(projectWorkflow.data?.waiting_reason ?? null);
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

	// Items come from the FULL listing, with `computed` forced false while a generation
	// is being replaced. `buildPickableMetrics` drops a metric whose results are absent,
	// so feeding it the settled subset would empty the picker the moment a recompute
	// started — the object the user selects with must not vanish because its output is
	// momentarily withheld, and marking everything uncomputed is what stops a selection
	// from painting a half-replaced generation.
	const catalogItems = $derived(
		indicatorResultsSettled
			? (listing.data?.items ?? [])
			: (listing.data?.items ?? []).map((it) => ({ ...it, computed: false }))
	);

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
	const indicatorNames = $derived(
		new Map((listing.data?.items ?? []).map((item) => [item.slug, item.name]))
	);
	const workflowView = $derived(
		buildAnalysisWorkflowView({
			workflow: observedWorkflow,
			detail: workflowDetail.data ?? null,
			analysis,
			indicatorNames,
			updating,
			running
		})
	);
	const workflowTimelineSteps = $derived(workflowView.timeline);
	const workflowSummary = $derived(
		activeObservedWorkflow
			? (workflowView.currentStepLabel ?? 'Running')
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
			: // The LABEL still comes from `overall_status` — incomplete setup blocks the
				// one command, it does not rename it. The banner below carries the reason;
				// a disabled button that explains itself in a tooltip explains it to nobody
				// on a touch screen.
				{
					// "Starting…" for the whole window between the POST and the poll
					// adopting the run — `updating` now spans exactly that. Silence there
					// is indistinguishable from a dead button, and auto-arrival makes it
					// worse: there is no click to remember having made.
					label: updating ? 'Starting…' : runLabel,
					kind: 'run',
					disabled: updating || !readiness.complete
				}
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
				// A 409 is not a failure of this request, it is an answer about the
				// project: a workflow is already in flight, and the remedy is to watch
				// it. Reported as an error it arrived red, with a raw uuid in it, over a
				// run that was doing fine.
				if ((error as { code?: string } | undefined)?.code === 'active_workflow_exists') {
					toast.info('The analysis is already running.');
					return;
				}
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
			// Adopt the new run now rather than at the idle poll cadence, and AWAIT it:
			// the `finally` below is what clears `updating`, so awaiting holds the
			// control disabled and reading "Starting…" until the poll actually reflects
			// the run. Returning immediately left an enabled button saying "Run
			// analysis" beside a bar saying "Not started" over a workflow that had in
			// fact started — and the natural response to that is to click again.
			await qc.invalidateQueries({
				queryKey: queryKeys.projectWorkflowState(projectStore.id)
			});
		} finally {
			updating = false;
		}
	}

	async function updateAnalysis() {
		// One request. The server decides which phases follow and keeps going even
		// if this tab closes. A normal rerun keeps the project's pinned source
		// snapshots; checking upstream for newer snapshots is a separate command.
		if (rerunStartPhase) {
			// No `refresh`: a retry after a crash wants the same inputs again, not a
			// re-download of every upstream source.
			await launchWorkflow({
				scope: 'through_descendants',
				start_phase: rerunStartPhase,
				target_phase: 'report_generation',
				recompute_policy: 'always'
			});
			return;
		}
		await launchWorkflow(
			isCurrent
				? {
						scope: 'through_descendants',
						start_phase: 'data_preparation',
						target_phase: 'report_generation',
						recompute_policy: 'always',
						source_update_mode: 'use_available'
					}
				: { source_update_mode: 'use_available' }
		);
	}

	// The Overview's run CTA lands here with `?autorun=1` and this fires the command
	// it named, so one decision costs one click. The Overview still executes nothing
	// — the intent travels in the address and Analysis remains the only launcher.
	//
	// The intent is HELD until the state that chooses the workflow has arrived, not
	// dropped: firing early makes `rerunStartPhase` null and `isCurrent` false, so a
	// failed or current project would send a bare `scope: 'required'`, come back with
	// an empty plan, and toast "Nothing to run" over a workflow the user just asked
	// to restart. Two bounded exits keep the hold from being forever — a query error,
	// and the settle itself.
	let autorunConsumed = false;
	$effect(() => {
		if (autorunConsumed) return;
		if (page.url.searchParams.get('autorun') !== '1') return;
		// The resume path applies a DEFAULT draft synchronously and hydrates after,
		// so readiness can be transiently incomplete on a project that is fine.
		if (projectStore.resuming) return;
		if (analysisState.isError || projectWorkflow.isError) {
			consumeAutorun();
			toast.error('Could not start the analysis — the project state is unavailable.');
			return;
		}
		// `undefined` is unsettled; `null` from the workflow query is a real answer
		// ("no workflow yet") and must not keep the intent waiting.
		if (!stateKnown || projectWorkflow.data === undefined) return;
		// Commit before anything can await, so a re-run of this effect cannot fire twice.
		consumeAutorun();
		// Both of these are already explained on screen — the Setup incomplete banner
		// below, and the bar's Cancel over a live run. A toast would say it twice, and
		// POSTing into a live run would answer a healthy state with a red 409.
		if (!readiness.complete) return;
		if (running) return;
		// `launchWorkflow` reads AND writes `updating`; reading it in this effect's
		// tracking scope would make its own `finally` re-run the effect.
		untrack(() => void updateAnalysis());
	});

	function consumeAutorun() {
		autorunConsumed = true;
		const url = new URL(page.url);
		url.searchParams.delete('autorun');
		// `goto`, NOT `replaceState` — for the reason `closeWorkflowInspector` gives
		// above: shallow routing's replaceState leaves `page.url` behind, and
		// `page.url` is what this effect and the inspector both read. `replaceState:
		// true` keeps the spent intent off the history stack, so neither a reload nor
		// Back can fire the run a second time.
		void goto(url, { keepFocus: true, noScroll: true, replaceState: true });
	}

	async function checkForSourceUpdates() {
		await launchWorkflow({
			scope: 'through_descendants',
			start_phase: 'data_preparation',
			target_phase: 'report_generation',
			recompute_policy: 'always',
			source_update_mode: 'check_for_updates'
		});
	}

	async function rerunPhase(phaseKey: string) {
		await launchWorkflow({
			scope: 'phase_only',
			start_phase: phaseKey,
			target_phase: phaseKey,
			recompute_policy: 'always',
			// Recompute from the source snapshot already pinned to the project.
			source_update_mode: 'use_available'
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
		grain: 'grid_cell';
		columns: ValueColumns;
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

	// ONE list. This used to be derived twice — a rail list from the full listing and
	// a picker list from the settled items, with different predicates — so a computed
	// non-numeric metric could appear in the picker and then do nothing when clicked.
	// `buildPickableMetrics` applies one predicate and resolves both surfaces:
	// `paint` (the choropleth) and `kpi` (the city figure). Order is the backend's.
	const pickableMetrics = $derived(
		buildPickableMetrics(metricsQuery.data?.items ?? [], catalogItems)
	);
	const metricByKey = $derived(new Map(pickableMetrics.map((m) => [m.key, m])));
	const itemBySlug = $derived(
		new Map(pickableMetrics.flatMap((m) => (m.paint ? [[m.paint.item.slug, m.paint.item]] : [])))
	);

	// selection.selectedSlug is a REAL indicator slug; the active metric is the one
	// whose painted surface holds it.
	const currentMetric = $derived(
		pickableMetrics.find((m) => m.paint?.item.slug === selection.selectedSlug) ?? null
	);
	const selectedItem = $derived(
		selection.selectedSlug ? (itemBySlug.get(selection.selectedSlug) ?? null) : null
	);

	// Auto-select the first metric the map can actually paint, in the displayed order,
	// so the auto-selection and the first visible row cannot disagree.
	const firstMetricItem = $derived(pickableMetrics.find((m) => m.paint)?.paint?.item ?? null);

	function selectFamily(key: string | null): void {
		const metric = key ? metricByKey.get(key) : null;
		if (metric?.paint) {
			selection.selectMetric(metric.paint.item.slug, metric.paint.item.result_set_id ?? null);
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
	// The geometry layer to paint. `grid_cell` is the portal's only map grain — the
	// choropleth surface — so this is a constant rather than a per-metric choice. It
	// stays named because the map, the tile lookup and the frame all key off it.
	//
	// A per-grain chart default (violin for dense point metrics, bars otherwise) used
	// to sit here. It is gone with the grain it switched on: `ResultsSelection` already
	// defaults `chartKind` to 'hist' and re-sets it on `reset()`, so the effect could
	// only ever have written the value already there.
	const grain = 'grid_cell' as const;

	// The manifest entry for the painted grain — where the map gets its tile URLs and
	// zoom range. Geometry is no longer fetched here at all: it is the same immutable
	// archive the input layers read, so switching metric costs one values request and
	// switching grain costs whatever tiles the viewport needs.
	const grainLayer = $derived(m?.layers.find((l) => l.type_slug === paintedGrain) ?? null);

	// The tile attribute for the selected metric, when this generation's archive
	// baked it in. Set ⇒ the map paints straight from the tile and we never fetch
	// or attach per-feature values at all. Measured on London: painting a metric
	// from the tile ran a zoom sequence in 1,062 ms with zero freeze-frames,
	// against 4,726 ms and 16 freezes for the same metric joined by feature-state.
	//
	// Read off the MANIFEST, which reports what the archive was built with — not
	// off the indicator list, which can name metrics computed after the tiles.
	const bakedAttribute = $derived(
		selection.selectedSlug && grainLayer?.baked_indicators?.includes(selection.selectedSlug)
			? selection.selectedSlug
			: null
	);

	// The map frames the UNBUFFERED analysis region. Derive its bounds from the
	// same `region` GeoJSON the AOI layer draws (shared TanStack key → one fetch),
	// filtered to the real boundary (no buffer halo on Results).
	const regionLayer = layerGeojsonQuery(
		projectId,
		() => 'region',
		() => ready,
		() => m?.version ?? null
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
	// Still fetched even when the metric is baked into the tiles. The tiles supply
	// the PAINT; this supplies the distribution chart and — load-bearing — the
	// colour breaks, which `choroplethScale` computes client-side over every value.
	// Dropping it blanks the chart and degenerates the scale.
	//
	// Retiring it needs a server-side summary per metric (min/max + percentile
	// resample), which is exactly the `ChoroplethStats` shape the manifest already
	// carries for observation-backed layers. Until that exists, this stays.
	//
	// The id sidecar (365,175 x 16 B = 5.8 MB on London) is fetched only when
	// something will actually join values onto features by id — which a baked metric
	// never does, because the map paints straight from the tile.
	//
	// Deliberately NOT keyed off `bakedAttribute`: that reads `grainLayer`, which
	// reads `paintedGrain`, which reads the committed `frame`, which this query
	// feeds — a cycle. This asks the manifest about the SELECTED grain and slug
	// directly, which is also the right question for a fetch decision: it concerns
	// the selection being loaded, not the frame still on screen.
	const selectionIsBaked = $derived(
		!!selection.selectedSlug &&
			!!m?.layers
				.find((l) => l.type_slug === grain)
				?.baked_indicators?.includes(selection.selectedSlug)
	);
	const valuesQuery = resultValuesQuery(
		projectId,
		() => selection.selectedResultSetId,
		() => !selectionIsBaked
	);
	// The city figure is READ, never recomputed. The pipeline already produced it as a
	// region-grain indicator — a coverage-weighted population mean — and the browser
	// averaging the painted grid instead gave a different, wrong number: an unweighted
	// mean over map squares counts a sparse cell the same as a dense one. Aggregation
	// belongs to the compute layer; this tier only formats.
	//
	// Gated on the metric actually having a city figure, so it never fires for one that
	// has none. A region result set holds exactly one row.
	const cityValueQuery = resultValuesQuery(
		projectId,
		() => currentMetric?.kpi?.item.result_set_id ?? null,
		// A region result set is one row and is read positionally; nothing joins it.
		() => false
	);
	const cityValue = $derived.by(() => {
		const kpi = currentMetric?.kpi;
		const data = cityValueQuery.data;
		if (!kpi || !data || data.resultSetId !== kpi.item.result_set_id) return null;
		// A region result set holds exactly one row — the first finite entry.
		const value = data.values.find((v) => Number.isFinite(v));
		if (value === undefined) return null;
		return {
			value,
			label: currentMetric!.label,
			unitLabel: currentMetric!.unitLabel,
			basisNote: kpi.basisNote
		};
	});
	// Commit a new painted frame ONLY when the selected metric is fully ready: its values
	// (for this result_set) AND its grain's geometry, both settled. Until then `view`
	// keeps the previous frame on screen, so every switch (same- OR cross-grain) and
	// recompute swaps atomically in one paint — never blanking. The reusable HeldFrame
	// controller ($lib/async/heldFrame.svelte.ts) owns this; the map reads only the
	// committed frame, never in-flight query data.
	$effect(() => {
		const rsid = selection.selectedResultSetId;
		const ready = !!selectedItem && valuesQuery.data?.resultSetId === rsid;
		view.sync(rsid, ready, () => ({
			item: selectedItem!,
			grain,
			columns: valuesQuery.data!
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
	const values = $derived.by(() => {
		if (!frame) return [];
		// Finite entries only (NaN = no value in the columns transport), minus the
		// empty floor — the same population the map paints.
		const out: number[] = [];
		const vs = frame.columns.values;
		for (let i = 0; i < vs.length; i++) {
			const v = vs[i];
			if (Number.isFinite(v) && (emptyBelow == null || v >= emptyBelow)) out.push(v);
		}
		return out;
	});
	const paintedGrain = $derived<'grid_cell'>(frame?.grain ?? grain);
	const paintedLabel = $derived(
		(frame
			? (pickableMetrics.find((m) => m.paint?.item.slug === frame.item.slug)?.label ??
				frame.item.name)
			: '') || ''
	);
	// The PAINT surface's own phrase, not the family's: at grid grain the
	// access families are per-cell scores, while the family phrase ("% with
	// access") describes the regional population share.
	const paintedUnit = $derived(
		frame
			? (pickableMetrics.find((m) => m.paint?.item.slug === frame.item.slug)?.paint?.unitLabel ??
					'')
			: ''
	);

	// A unit with an absolute range (percentages) rules by that range, not by this
	// city's spread — otherwise every city gets its own ruler and the comparison GHSCI
	// exists to make is unreadable. Null for the rest, which classify from their data.
	const fixed = $derived(fixedScaleFor(frame?.item.unit));
	// One scale shared by map + legend + chart: the shared client classifier over the
	// PAINTED frame's values, honouring the same method + class count + palette prefs as
	// the Explore map — unless the unit's scale is fixed, which pins both.
	const classification = $derived(fixed?.classification ?? prefsStore.prefs.classification);
	const scale = $derived(
		choroplethScale(
			values,
			classification,
			paletteRamp(prefsStore.prefs.palette, classification.classes),
			fixed?.domain
		)
	);
	// The legend's honesty line: how the breaks were chosen, and — the thing that sent
	// readers to the database — whether they separate this metric at all. Turin's mapped
	// transit is ~91% of cells at exactly 100, so the map is a near-uniform wash no
	// matter how it is classed; that is a finding, and the legend should say it.
	// Live camera zoom, reported by ResultsMap. Below the painted layer's
	// native_min_zoom the tiles carry overview blocks, and the legend must say
	// so instead of describing native cells.
	let mapZoom = $state<number | null>(null);
	const overviewNote = $derived.by(() => {
		const kind = overviewNoteKind({
			nativeMinZoom: grainLayer?.native_min_zoom,
			mapZoom,
			baked: Boolean(bakedAttribute),
			unit: frame?.item.unit
		});
		if (kind === null) return null;
		return kind === 'pop_weighted'
			? msg.legend_overview_pop_weighted()
			: msg.legend_overview_averaged();
	});
	const scaleCaveat = $derived(
		[
			fixed ? `Fixed ${fixed.domain[0]}–${fixed.domain[1]} scale` : null,
			scaleNote(scale, values, classification.classes),
			overviewNote
		]
			.filter(Boolean)
			.join(' · ') || null
	);

	const metricLabel = $derived(currentMetric?.label ?? selectedItem?.name ?? '');
	// The reader-facing phrase, never the catalog token. Panels and the map tooltip
	// print this straight — `selectedItem.unit` here is what put "52 percent_0_100"
	// under every hovered feature.
	const metricUnit = $derived(currentMetric?.unitLabel ?? '');

	// The single prop every panel receives. GETTERS, not a snapshot: each access
	// re-reads the `$derived` above, so panels stay reactive without this file
	// having to own or duplicate their state. Adding a field here is how a future
	// panel gets new data — no existing panel's signature changes.
	const workspace: AnalysisWorkspace = {
		get projectId() {
			return projectStore.id;
		},
		get metrics() {
			return pickableMetrics;
		},
		get selectedFamilyKey() {
			return currentMetric?.key ?? null;
		},
		get selectedMetric() {
			return currentMetric;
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
		get metricLoading() {
			return metricLoading;
		},
		get cityValue() {
			return cityValue;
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
		onCheckForUpdates={checkForSourceUpdates}
		onPhaseAction={rerunPhase}
	/>

	{#if projectStore.id && !readiness.complete}
		<!-- Not dismissible: this IS the state of the surface, and the run control
			 above is disabled because of it. Links to the FIRST gap — the same
			 `missingRequired` order the Overview checklist and the settings footer
			 walk, so all three name the same next section. -->
		<div class="shrink-0 px-4 py-3">
			<InlineMessage
				variant="warning"
				title="Setup incomplete"
				description={`${readiness.missingRequired.map((s) => s.label).join(', ')} ${
					readiness.missingRequired.length === 1 ? 'is' : 'are'
				} required before the analysis can run.`}
				actionHref={projectPath(projectStore.id, readiness.missingRequired[0].href)}
				actionLabel={`Go to ${readiness.missingRequired[0].label}`}
			/>
		</div>
	{/if}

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
			<svelte:boundary onerror={(e) => console.error('analysis rail failed to render', e)}>
				<AnalysisRail {workspace} />
				{#snippet failed(error, reset)}
					<RenderFailure title={msg.boundary_analysis_panel_failed()} {error} {reset} />
				{/snippet}
			</svelte:boundary>

			<div
				class="relative min-h-0 w-full min-w-0 flex-1"
				data-tour={TOUR_ANCHORS.map}
				{...{ [TOUR_RESULTS_ATTR]: pickableMetrics.some((m) => m.paint) }}
			>
				<!-- A failure explains itself WITHOUT taking the surface: the map keeps
					 working while the banner names what broke and routes to the full
					 diagnostics in the inspector. InlineMessage sets role/aria-live itself,
					 which is what replaces the `role="alert"` that RunFailure used to carry
					 when it owned the page. -->
				{#if capacityWait}
					<!-- Sits where the failure banner sits, but reads as a wait rather
						 than a fault: `info` keeps `role="status"`/`aria-live="polite"`, so
						 a screen reader is told once, calmly, instead of being interrupted
						 by an alert for something that is not broken. No dismiss — the
						 condition is the server's to clear, not the reader's. -->
					<div class="bg-card absolute inset-x-3 top-3 z-10 rounded-lg shadow-lg">
						<InlineMessage variant="info" title="Waiting for capacity" description={capacityWait} />
					</div>
				{:else if showFailureBanner}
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
				<!-- MapLibre's style/tile edge cases are throw-prone; a boundary keeps a
					 map failure local (panel + workflow bar stay usable) instead of
					 blanking the SPA. reset() re-renders the map from current state. -->
				<svelte:boundary onerror={(e) => console.error('results map failed to render', e)}>
					<ResultsMap
						projectId={projectStore.id}
						{grainLayer}
						columns={frame?.columns ?? null}
						{bakedAttribute}
						{scale}
						grain={paintedGrain}
						hideBelowValue={emptyBelow}
						metricLabel={paintedLabel}
						metricUnit={paintedUnit}
						onZoom={(z) => (mapZoom = z)}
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
						<GraduatedLegend {scale} label={paintedLabel} note={scaleCaveat} />
					</div>
				{/if}
			</div>
		</div>
	</div>
{/snippet}
