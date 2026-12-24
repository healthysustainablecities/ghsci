import type { ReadonlyURL } from '$app/state';
import { analysisStateQuery } from '#lib/api/analysis.js';
import { runHistoryQuery } from '#lib/api/runHistory.svelte.js';
import { projectIndicatorsQuery } from '#lib/api/indicators.js';
import { catalogEnumsQuery } from '#lib/api/queries.js';
import { api } from '#lib/api/client.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { problemMessage, settled } from '#lib/api/submit.js';
import type { ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import {
	cancelRun,
	isWorkflowTerminal,
	projectWorkflowStateQuery,
	startWorkflow,
	workflowRunDetailQuery,
	type WorkflowStartRequest,
	type WorkflowState
} from '#lib/api/workflow.js';
import {
	failedIndicators,
	latestIndicatorRun,
	staleIndicators
} from '#lib/analysis/indicatorMarks.js';
import { buildAnalysisWorkflowView } from '#lib/components/analysis/workflowModel.js';
import type { Topic } from '#lib/components/indicators/families.js';
import type { WorkflowBarAction, WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { projectPath } from '#lib/nav/paths.js';
import * as m from '#lib/paraglide/messages.js';
import { getProjectReadiness } from '#lib/settings/readiness.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { clock } from '#lib/workflow/clock.svelte.js';
import {
	isRunActive,
	runAffected,
	type RunNotice,
	type RunStatusSource
} from '#lib/workflow/runStatus.js';
import { runCommandLabel, runLabel as statusLabel } from '#lib/workflow/vocabulary.js';
import { useQueryClient } from '@tanstack/svelte-query';
import { untrack } from 'svelte';
import { SvelteMap, SvelteSet, SvelteURL } from 'svelte/reactivity';
import { toast } from 'svelte-sonner';

interface WorkflowNavigation {
	url: () => ReadonlyURL;
	navigate: (url: URL, options: { reset: false; replace?: true }) => void;
}

/** Project workflow state machine. It is the sole owner of launch/retry/cancel,
 * watched terminal transitions, autorun consumption and the run log's URL state,
 * and it is the run-status chip's source while the Analysis page is mounted. */
export function createAnalysisWorkflowController(options: {
	projectId: () => string;
	config: () => ProjectDraftConfig;
	resuming: () => boolean;
	/** Saves an unsaved settings edit; `false` when it could not be saved. */
	saved: () => Promise<boolean>;
	workspace: () => ProjectWorkspaceManifest | undefined;
	workspaceUnavailable: () => boolean;
	navigation: WorkflowNavigation;
}) {
	const { projectId, navigation } = options;
	const queryClient = useQueryClient();
	const analysisState = analysisStateQuery(projectId);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const analysisFailure = lastFailure(analysisState);
	const workflowFailure = lastFailure(projectWorkflow);
	const analysis = $derived(analysisState.data);
	const readiness = $derived(getProjectReadiness(options.config()));
	const stateKnown = $derived(analysis !== undefined);
	const isCurrent = $derived(analysis?.overall_status === 'current');
	const runLabel = $derived(runCommandLabel(analysis?.overall_status));
	const affected = $derived(runAffected(analysis));
	const running = $derived(isRunActive(analysis, projectWorkflow.data));
	const actions = $derived(new SvelteSet(options.workspace()?.actions ?? []));
	const canLaunch = $derived(
		['run_workflow', 'update_workflow', 'rerun_workflow', 'retry_workflow'].some((action) =>
			actions.has(action as ProjectWorkspaceManifest['actions'][number])
		)
	);

	const analysisFailed = $derived(analysis?.overall_status === 'failed');
	const failedRunId = $derived(
		!analysisFailed
			? null
			: (analysis?.last_failed_phase_run_id ??
					(analysis?.map_layers.status === 'failed'
						? (analysis.map_layers.run_id ?? null)
						: (analysis?.indicators.run_id ?? null)))
	);
	const rerunStartPhase = $derived(
		!analysisFailed
			? null
			: (analysis?.last_failed_phase ??
					(analysis?.map_layers.status !== 'current'
						? 'data_preparation'
						: 'indicator_computation'))
	);
	const inspectorOpen = $derived(navigation.url().searchParams.get('panel') === 'workflow');

	const observedWorkflow = $derived(projectWorkflow.data ?? null);
	const activeWorkflow = $derived(
		observedWorkflow && !isWorkflowTerminal(observedWorkflow.status) ? observedWorkflow : null
	);
	// The phases the active run will reach but has not started.
	const pendingPhases = $derived(
		(activeWorkflow?.phases ?? [])
			.filter((phase) => ['pending', 'blocked', 'ready'].includes(phase.status))
			.map((phase) => phase.phase_key)
	);
	// The step rows of the run on screen, always: the chip names the step running
	// now, the indicator panel counts what is coming, and after a run ends the
	// summary gives the failed steps' reasons. A settled run is fetched once.
	const workflowDetail = workflowRunDetailQuery(
		() => observedWorkflow?.workflow_run_id ?? null,
		() => true
	);
	// The run log's earlier runs, and where the failed dots come from: the latest
	// run that computed indicators, so a later data-only run does not clear them.
	const history = runHistoryQuery(projectId, () => observedWorkflow?.workflow_run_id ?? null);
	const indicatorRun = workflowRunDetailQuery(
		() => latestIndicatorRun(history.data)?.workflow_run_id ?? null,
		() => true
	);
	const stale = $derived(staleIndicators(analysis));
	const failed = $derived(failedIndicators(indicatorRun.data));
	const indicatorList = projectIndicatorsQuery(projectId);
	const enums = catalogEnumsQuery();
	const topics = $derived((enums.data as { topics?: Topic[] } | undefined)?.topics ?? []);
	let updating = $state(false);
	let rebuilding = $state(false);
	let cancelling = $state(false);
	const indicatorCatalog = $derived(
		new SvelteMap(
			(indicatorList.data?.items ?? []).map((item) => [
				item.slug,
				{ name: item.name, category: item.category ?? null, order: item.execution_order }
			])
		)
	);
	const view = $derived(
		buildAnalysisWorkflowView({
			workflow: observedWorkflow,
			detail: workflowDetail.data ?? null,
			analysis,
			indicatorCatalog,
			topics,
			updating,
			running
		})
	);
	const summary = $derived(
		activeWorkflow
			? (view.currentStepLabel ?? 'Running')
			: observedWorkflow
				? `Last run ${statusLabel(observedWorkflow.status).toLowerCase()}`
				: 'Not started'
	);
	// The server holds the workflow in `cancelling` until the worker has stopped
	// (up to 30 s for a step that cannot be interrupted). The press stays
	// acknowledged for all of it, not only while the POST is in the air.
	const stopping = $derived(cancelling || activeWorkflow?.status === 'cancelling');
	const barAction = $derived<WorkflowBarAction | null>(
		running
			? activeWorkflow && actions.has('cancel_workflow')
				? { label: stopping ? 'Cancelling…' : 'Cancel', kind: 'cancel', disabled: stopping }
				: null
			: canLaunch
				? {
						label: updating ? 'Starting…' : runLabel,
						kind: 'run',
						disabled: updating || !readiness.complete
					}
				: null
	);

	/** One run's phases, as the run log draws them (an earlier run's detail). */
	function viewOfRun(run: WorkflowState): WorkflowPhaseView[] {
		return buildAnalysisWorkflowView({
			workflow: run,
			detail: run,
			analysis: undefined,
			indicatorCatalog,
			topics,
			updating: false,
			running: false
		}).timeline.filter((phase) => phase.inRun !== false);
	}

	// Either poll failing means the server is not answering.
	const offline = $derived(
		options.workspaceUnavailable() ||
			analysisFailure.current !== null ||
			workflowFailure.current !== null
	);
	const notice = $derived<RunNotice | null>(
		offline
			? { kind: 'offline', text: m.run_notice_offline() }
			: projectWorkflow.data?.waiting_reason
				? { kind: 'capacity', text: projectWorkflow.data.waiting_reason }
				: null
	);

	function setInspector(open: boolean): void {
		if (open === inspectorOpen) return;
		const url = new SvelteURL(navigation.url().href);
		if (open) url.searchParams.set('panel', 'workflow');
		else url.searchParams.delete('panel');
		navigation.navigate(url, { reset: false, ...(open ? {} : { replace: true }) });
	}

	// The end of a run is announced here; its data is refreshed by the top bar.
	let watchedRunId: string | null = null;
	$effect(() => {
		const workflow = projectWorkflow.data;
		if (!workflow) return;
		if (!isWorkflowTerminal(workflow.status)) {
			watchedRunId = workflow.workflow_run_id;
			return;
		}
		if (watchedRunId !== workflow.workflow_run_id) return;
		watchedRunId = null;
		// Success says itself on the run chip.
		if (workflow.status === 'failed')
			toast.error('Analysis stopped. Review diagnostics for the safe next step.');
		else if (workflow.status === 'cancelled') toast.info('Analysis cancelled.');
	});

	async function launch(body: WorkflowStartRequest = {}): Promise<void> {
		if (updating) return;
		updating = true;
		try {
			// The server plans the run from the draft it holds, and the autosave waits a
			// second after an edit: save first, or the run uses the settings before it.
			if (!(await options.saved())) {
				toast.error('Could not save your settings, so the analysis was not started.');
				return;
			}
			const { data, error } = await startWorkflow(projectId(), body);
			if (error || !data) {
				if ((error as { code?: string } | undefined)?.code === 'active_workflow_exists')
					toast.info('The analysis is already running.');
				else toast.error(problemMessage(error, 'Could not start the analysis.'));
				return;
			}
			if (!(data as { workflow_run_id: string }).workflow_run_id) {
				toast.info('Nothing to run — every selected phase is already current.');
				return;
			}
			await queryClient.invalidateQueries({
				queryKey: queryKeys.projectWorkflowState(projectId())
			});
			await queryClient.invalidateQueries({ queryKey: queryKeys.projectWorkspace(projectId()) });
		} finally {
			updating = false;
		}
	}

	async function update(): Promise<void> {
		if (rerunStartPhase) {
			await launch({
				scope: 'through_descendants',
				start_phase: rerunStartPhase,
				target_phase: 'report_generation',
				recompute_policy: 'always'
			});
		} else
			await launch(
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

	async function cancel(): Promise<void> {
		const id = activeWorkflow?.workflow_run_id;
		if (!id || cancelling) return;
		cancelling = true;
		try {
			await cancelRun(id);
		} finally {
			cancelling = false;
		}
	}

	async function rebuild(): Promise<void> {
		if (!projectId()) return;
		rebuilding = true;
		try {
			const { error } = await settled(
				api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: projectId() } }
				})
			);
			if (error) {
				toast.error(problemMessage(error, 'Could not reset the project data.'));
				return;
			}
			await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
			await update();
		} finally {
			rebuilding = false;
		}
	}

	let autorunConsumed = false;
	function consumeAutorun(): void {
		autorunConsumed = true;
		const url = new SvelteURL(navigation.url().href);
		url.searchParams.delete('autorun');
		navigation.navigate(url, { reset: false, replace: true });
	}
	$effect(() => {
		// `1`: the run the project's state asks for; `report`: the report step alone.
		const autorun = navigation.url().searchParams.get('autorun');
		if (autorunConsumed || (autorun !== '1' && autorun !== 'report') || options.resuming()) return;
		if (offline) {
			consumeAutorun();
			toast.error('Could not start the analysis — the project state is unavailable.');
			return;
		}
		// The workspace too: `canLaunch` reads its actions, and arriving from the
		// Overview the other two are already cached while it is still loading.
		if (!stateKnown || projectWorkflow.data === undefined || options.workspace() === undefined)
			return;
		consumeAutorun();
		if (readiness.complete && canLaunch && !running)
			untrack(() => void (autorun === 'report' ? rerunPhase('report_generation') : update()));
	});

	const source: RunStatusSource = {
		get phases() {
			return view.timeline;
		},
		get running() {
			return running;
		},
		get action() {
			return barAction;
		},
		get setup() {
			const missing = readiness.missingRequired[0];
			return missing
				? { label: missing.label, href: projectPath(projectId(), missing.href) }
				: null;
		},
		get notice() {
			return notice;
		},
		get lastStatus() {
			return observedWorkflow?.status ?? null;
		},
		get now() {
			return clock.now;
		},
		get affected() {
			return affected;
		},
		onAction: (kind) =>
			kind === 'cancel' ? cancel() : kind === 'report' ? rerunPhase('report_generation') : update(),
		onCheckForUpdates: () => checkForSourceUpdates(),
		onPhaseAction: (phase: string) => rerunPhase(phase),
		onOpenLog: () => setInspector(true)
	};

	function checkForSourceUpdates() {
		return launch({
			scope: 'through_descendants',
			start_phase: 'data_preparation',
			target_phase: 'report_generation',
			recompute_policy: 'always',
			source_update_mode: 'check_for_updates'
		});
	}
	function rerunPhase(phase: string) {
		return launch({
			scope: 'phase_only',
			start_phase: phase,
			target_phase: phase,
			recompute_policy: 'always',
			source_update_mode: 'use_available'
		});
	}

	return {
		analysisState,
		/** What the run-status chip reads while this page is mounted. */
		source,
		/** Indicators the next run recomputes, by key or slug. */
		get staleIndicators(): ReadonlySet<string> {
			return stale;
		},
		/** Indicators that failed in the latest run that computed indicators. */
		get failedIndicators(): ReadonlySet<string> {
			return failed;
		},
		/** The run on screen. */
		get lastRun() {
			return observedWorkflow
				? { id: observedWorkflow.workflow_run_id, status: observedWorkflow.status }
				: null;
		},
		/** The project's runs, newest first; null when the server keeps none. */
		get history() {
			return history.data ?? [];
		},
		viewOfRun,
		get readiness() {
			return readiness;
		},
		get timeline() {
			return view.timeline;
		},
		get running() {
			return running;
		},
		get pendingPhases() {
			return pendingPhases;
		},
		get summary() {
			return summary;
		},
		get inspectorOpen() {
			return inspectorOpen;
		},
		get rebuilding() {
			return rebuilding;
		},
		get failedRunId() {
			return failedRunId;
		},
		openInspector: () => setInspector(true),
		closeInspector: () => setInspector(false),
		rebuild,
		checkForSourceUpdates,
		rerunPhase
	};
}
