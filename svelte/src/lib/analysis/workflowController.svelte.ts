import type { ReadonlyURL } from '$app/state';
import { analysisStateQuery } from '#lib/api/analysis.js';
import { projectIndicatorsQuery } from '#lib/api/indicators.js';
import { catalogEnumsQuery } from '#lib/api/queries.js';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { problemMessage } from '#lib/api/submit.js';
import type { ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import {
	cancelWorkflow,
	isWorkflowTerminal,
	projectWorkflowStateQuery,
	startWorkflow,
	workflowRunDetailQuery,
	type WorkflowStartRequest
} from '#lib/api/workflow.js';
import { buildAnalysisWorkflowView } from '#lib/components/analysis/workflowModel.js';
import type { Topic } from '#lib/components/indicators/families.js';
import type { WorkflowBarAction } from '#lib/components/workflow/model.js';
import { getProjectReadiness } from '#lib/settings/readiness.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import {
	affectedLine,
	runCommandLabel,
	runLabel as statusLabel
} from '#lib/workflow/vocabulary.js';
import { useQueryClient } from '@tanstack/svelte-query';
import { untrack } from 'svelte';
import { SvelteMap, SvelteSet, SvelteURL } from 'svelte/reactivity';
import { toast } from 'svelte-sonner';

interface WorkflowNavigation {
	url: () => ReadonlyURL;
	navigate: (url: URL, options: { reset: false; replace?: true }) => void;
}

/** Project workflow state machine. It is the sole owner of launch/retry/cancel,
 * watched terminal transitions, autorun consumption and inspector URL state. */
export function createAnalysisWorkflowController(options: {
	projectId: () => string;
	config: () => ProjectDraftConfig;
	resuming: () => boolean;
	workspace: () => ProjectWorkspaceManifest | undefined;
	workspaceUnavailable: () => boolean;
	navigation: WorkflowNavigation;
}) {
	const { projectId, navigation } = options;
	const queryClient = useQueryClient();
	const analysisState = analysisStateQuery(projectId);
	const projectWorkflow = projectWorkflowStateQuery(projectId);
	const analysis = $derived(analysisState.data);
	const readiness = $derived(getProjectReadiness(options.config()));
	const stateKnown = $derived(analysis !== undefined);
	const isCurrent = $derived(analysis?.overall_status === 'current');
	const runLabel = $derived(runCommandLabel(analysis?.overall_status));
	// What the next run would update and check, from the parts that are out of date.
	const affected = $derived(
		affectedLine(
			analysis
				? [analysis.map_layers, analysis.indicators, analysis.reports].flatMap(
						(component) => component?.affected ?? []
					)
				: []
		)
	);
	const running = $derived(
		analysis?.overall_status === 'running' ||
			!!(projectWorkflow.data && !isWorkflowTerminal(projectWorkflow.data.status))
	);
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
	let dismissedFailure = $state<string | null>(null);
	const failureKey = $derived(failedRunId ?? 'no-run-id');
	const showFailureBanner = $derived(analysisFailed && dismissedFailure !== failureKey);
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
	// The step rows load for as long as a run goes, inspector open or not: the
	// workflow bar names the step running now, and the indicator rail panel counts
	// what is coming from the scheduled steps.
	const workflowDetail = workflowRunDetailQuery(
		() => observedWorkflow?.workflow_run_id ?? null,
		() => inspectorOpen || !!activeWorkflow
	);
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
	const barAction = $derived<WorkflowBarAction | null>(
		running
			? activeWorkflow && actions.has('cancel_workflow')
				? { label: cancelling ? 'Cancelling…' : 'Cancel', kind: 'cancel', disabled: cancelling }
				: null
			: canLaunch
				? {
						label: updating ? 'Starting…' : runLabel,
						kind: 'run',
						disabled: updating || !readiness.complete
					}
				: null
	);

	function setInspector(open: boolean): void {
		if (open === inspectorOpen) return;
		const url = new SvelteURL(navigation.url().href);
		if (open) url.searchParams.set('panel', 'workflow');
		else url.searchParams.delete('panel');
		navigation.navigate(url, { reset: false, ...(open ? {} : { replace: true }) });
	}

	function invalidateOutputs(): void {
		const id = projectId();
		if (!id) return;
		for (const key of [
			queryKeys.projectWorkspace(id),
			queryKeys.analysisState(id),
			queryKeys.layers(id),
			queryKeys.projectAssets(id),
			queryKeys.projectWorkflowState(id)
		])
			void queryClient.invalidateQueries({ queryKey: key });
	}

	let watchedRunId: string | null = null;
	$effect(() => {
		const workflow = projectWorkflow.data;
		if (!workflow) return;
		if (!isWorkflowTerminal(workflow.status)) {
			watchedRunId = workflow.workflow_run_id;
			// No invalidation while running, deliberately: the workspace query
			// polls at 1.5s and the layer manifest at 2.5s for as long as
			// `workflowActivity.running` holds, so mid-run freshness is already
			// covered and invalidating here would only duplicate those fetches.
			return;
		}
		if (watchedRunId !== workflow.workflow_run_id) return;
		watchedRunId = null;
		// Success says itself in the workflow bar, which turns green for a moment.
		if (workflow.status === 'failed')
			toast.error('Analysis stopped. Review diagnostics for the safe next step.');
		else if (workflow.status === 'cancelled') toast.info('Analysis cancelled.');
		invalidateOutputs();
	});

	async function launch(body: WorkflowStartRequest = {}): Promise<void> {
		if (updating) return;
		updating = true;
		try {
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
			const { error } = await cancelWorkflow(id);
			if (error) toast.error(problemMessage(error, 'Could not cancel the analysis.'));
		} finally {
			cancelling = false;
		}
	}

	async function rebuild(): Promise<void> {
		if (!projectId()) return;
		rebuilding = true;
		try {
			const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
				params: { path: { project_id: projectId() } }
			});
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
		if (
			autorunConsumed ||
			navigation.url().searchParams.get('autorun') !== '1' ||
			options.resuming()
		)
			return;
		if (options.workspaceUnavailable() || analysisState.isError || projectWorkflow.isError) {
			consumeAutorun();
			toast.error('Could not start the analysis — the project state is unavailable.');
			return;
		}
		// The workspace too: `canLaunch` reads its actions, and arriving from the
		// Overview the other two are already cached while it is still loading.
		if (!stateKnown || projectWorkflow.data === undefined || options.workspace() === undefined)
			return;
		consumeAutorun();
		if (readiness.complete && canLaunch && !running) untrack(() => void update());
	});

	return {
		analysisState,
		/** The built methodology's transit coverage gate (null when it has none). */
		get coverageGate() {
			return indicatorList.data?.gtfs_coverage_gate ?? null;
		},
		get readiness() {
			return readiness;
		},
		get timeline() {
			return view.timeline;
		},
		/** A run of THIS project is going, by this page's own poll (the app-wide
		 *  activity signal can still hold the previous project's run). */
		get workflowActive() {
			return !!activeWorkflow;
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
		get barAction() {
			return barAction;
		},
		get affected() {
			return affected;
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
		get showFailureBanner() {
			return showFailureBanner;
		},
		get capacityWait() {
			return projectWorkflow.data?.waiting_reason ?? null;
		},
		openInspector: () => setInspector(true),
		closeInspector: () => setInspector(false),
		toggleInspector: () => setInspector(!inspectorOpen),
		dismissFailure: () => (dismissedFailure = failureKey),
		rebuild,
		checkForSourceUpdates: () =>
			launch({
				scope: 'through_descendants',
				start_phase: 'data_preparation',
				target_phase: 'report_generation',
				recompute_policy: 'always',
				source_update_mode: 'check_for_updates'
			}),
		rerunPhase: (phase: string) =>
			launch({
				scope: 'phase_only',
				start_phase: phase,
				target_phase: phase,
				recompute_policy: 'always',
				source_update_mode: 'use_available'
			}),
		handleBarAction: () => (barAction?.kind === 'cancel' ? cancel() : update())
	};
}
