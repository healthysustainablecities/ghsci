import { goto } from '$app/navigation';
import { page } from '$app/state';
import { analysisStateQuery } from '#lib/api/analysis.js';
import { api } from '#lib/api/client.js';
import {
	decidingStep,
	failedStepsOf,
	failurePresentation,
	runDiagnosticsQuery
} from '#lib/api/diagnostics.js';
import { projectIndicatorsQuery } from '#lib/api/indicators.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { catalogEnumsQuery } from '#lib/api/queries.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { runHistoryQuery } from '#lib/api/runHistory.svelte.js';
import { problemMessage, settled } from '#lib/api/submit.js';
import { projectWorkspaceQuery, type ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import {
	cancelRun,
	isWorkflowTerminal,
	projectWorkflowStateQuery,
	removeRuns,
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
import { activeProjectSection } from '#lib/nav/sections.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import { getProjectReadiness } from '#lib/settings/readiness.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { activePhase } from '#lib/workflow/phase.js';
import {
	isRunActive,
	leftOut,
	missingAnswer,
	runAffected,
	runStatus,
	type RunActionKind,
	type RunNotice
} from '#lib/workflow/runStatus.js';
import { reasonText, runCommandLabel } from '#lib/workflow/vocabulary.js';
import { useQueryClient } from '@tanstack/svelte-query';
import { untrack } from 'svelte';
import { SvelteMap, SvelteURL } from 'svelte/reactivity';
import { toast } from 'svelte-sonner';

const LAUNCHES: ProjectWorkspaceManifest['actions'] = [
	'run_workflow',
	'update_workflow',
	'rerun_workflow',
	'retry_workflow'
];

export type ProjectRun = ReturnType<typeof createProjectRun>;

const UNSTARTED = new Set(['pending', 'blocked']);

/** The run of one project: its state, and the sole place that starts, repeats, cancels and
 *  rebuilds it. `RunHost` makes it, and reads it out to every page of the project. */
export function createProjectRun(projectId: string) {
	const id = () => projectId;
	const queryClient = useQueryClient();
	const workspace = projectWorkspaceQuery(id);
	const analysisState = analysisStateQuery(id);
	const workflowState = projectWorkflowStateQuery(id);
	const workspaceFailure = lastFailure(workspace);
	const analysisFailure = lastFailure(analysisState);
	const workflowFailure = lastFailure(workflowState);

	const analysis = $derived(analysisState.data);
	const observed = $derived(workflowState.data ?? null);
	const active = $derived(observed && !isWorkflowTerminal(observed.status) ? observed : null);
	const running = $derived(isRunActive(analysis, observed));
	const readiness = $derived(getProjectReadiness(projectStore.config));
	const allowed = $derived(workspace.data?.actions ?? []);
	const canLaunch = $derived(LAUNCHES.some((action) => allowed.includes(action)));

	// A required download can fail while preparation continues. The header needs
	// those steps even with Details closed. Later phases poll details only when watched.
	const watching = $derived(
		currentRun.panelOpen || activeProjectSection(page.url.pathname, projectId) === 'analysis'
	);
	const detail = workflowRunDetailQuery(
		() => observed?.workflow_run_id ?? null,
		() =>
			watching || !running || activePhase(active?.phases ?? [])?.phase_key === 'data_preparation'
	);
	const history = runHistoryQuery(id, () => observed?.workflow_run_id ?? null);
	// Where the failed dots come from: the latest run that computed indicators, so a later
	// data-only run does not clear them.
	const indicatorRun = workflowRunDetailQuery(
		() => latestIndicatorRun(history.data)?.workflow_run_id ?? null,
		() => watching
	);
	const stale = $derived(staleIndicators(analysis));
	const failed = $derived(failedIndicators(indicatorRun.data));

	const indicatorList = projectIndicatorsQuery(id);
	const enums = catalogEnumsQuery();
	const topics = $derived((enums.data as { topics?: Topic[] } | undefined)?.topics ?? []);
	const indicatorCatalog = $derived(
		new SvelteMap(
			(indicatorList.data?.items ?? []).map((item) => [
				item.slug,
				{ name: item.name, category: item.category ?? null, order: item.execution_order }
			])
		)
	);

	let updating = $state(false);
	let rebuilding = $state(false);
	let cancelling = $state(false);
	// The server holds the workflow in `cancelling` until the worker has stopped
	// (up to 30 s for a step that cannot be interrupted). The press stays
	// acknowledged for all of it, not only while the POST is in the air.
	const stopping = $derived(cancelling || active?.status === 'cancelling');
	const action = $derived<WorkflowBarAction | null>(
		running
			? active
				? {
						label: stopping ? m.run_cancelling_short() : m.confirm_cancel(),
						kind: 'cancel',
						disabled: stopping
					}
				: null
			: canLaunch
				? {
						label: updating ? m.run_starting() : runCommandLabel(analysis?.overall_status),
						kind: 'run',
						disabled: updating || !readiness.complete
					}
				: null
	);
	const phases = $derived(
		buildAnalysisWorkflowView({
			workflow: observed,
			detail: detail.data ?? null,
			analysis,
			indicatorCatalog,
			topics,
			updating,
			running
		}).map((phase) =>
			// What the run will still reach waits for it, whatever its last result is worth.
			running && phase.inRun !== false && UNSTARTED.has(phase.status)
				? { ...phase, freshness: undefined }
				: phase
		)
	);
	/** An earlier run's own phases: what it did, not what its results are worth today. */
	function viewOfRun(run: WorkflowState): WorkflowPhaseView[] {
		return buildAnalysisWorkflowView({
			workflow: run,
			detail: run,
			analysis: undefined,
			indicatorCatalog,
			topics,
			updating: false,
			running: false
		})
			.filter((phase) => phase.inRun !== false)
			.map((phase) => ({
				...phase,
				freshness: undefined,
				status: UNSTARTED.has(phase.status) ? 'not_started' : phase.status
			}));
	}

	// --- what went wrong --------------------------------------------------------
	const troubled = $derived(
		running
			? null
			: (phases.find((phase) => phase.status === 'failed') ?? phases.find(leftOut) ?? null)
	);
	const diagnostics = runDiagnosticsQuery(() => troubled?.runId ?? null);
	const diagnosticsFailure = lastFailure(diagnostics);
	// Whether what went wrong is still about the settings as they are now. Once they have
	// changed, the server no longer holds the failure against them.
	const standing = $derived(
		troubled?.status === 'failed'
			? !!analysis?.last_failed_phase_run_id
			: analysis?.overall_status === 'current'
	);
	// Unknown until the reasons are read; where they cannot be, nothing speaks against it.
	// A run can also fail as its results are published, with every phase done.
	const retry = $derived.by(() => {
		if (!troubled || !standing) return true;
		if (!troubled.runId || diagnosticsFailure.current) return true;
		if (!diagnostics.data) return undefined;
		const step = decidingStep(failedStepsOf(diagnostics.data));
		return step ? failurePresentation(step).showRetry : true;
	});

	// A run going is followed by its own state alone: while that answers, no other read that
	// fails may hide its progress or Cancel. At rest all three say what can be run.
	const offline = $derived(
		(active ? [workflowFailure] : [workspaceFailure, analysisFailure, workflowFailure]).some(
			({ current }) => current !== null
		)
	);
	const notice = $derived<RunNotice | null>(
		offline
			? { kind: 'offline', text: m.run_notice_offline() }
			: (analysis === undefined && analysisFailure.current === null) ||
				  workflowState.data === undefined ||
				  // At rest the command comes with it.
				  (!running && workspace.data === undefined)
				? { kind: 'loading', text: m.spinner_loading() }
				: observed?.waiting_reason
					? { kind: 'capacity', text: observed.waiting_reason }
					: null
	);
	const setup = $derived.by(() => {
		const missing = readiness.missingRequired[0];
		return missing ? { label: missing.label, href: projectPath(projectId, missing.href) } : null;
	});
	const status = $derived(
		runStatus({
			phases,
			running,
			action,
			retry,
			setup,
			notice,
			lastStatus: observed?.status ?? null
		})
	);

	/** Which results the reader sees, where that is not plain from the state. The listed ones
	 *  can be read, and they are always one whole earlier set. */
	const seen = $derived.by((): string | null => {
		const listed = workspace.data;
		if (offline || !listed || (!running && setup)) return null;
		const made = [listed.map_indicators, listed.city_indicators, listed.area_indicators]
			.flatMap(({ items }) => (items ?? []).map((item) => Date.parse(item.completed_at ?? '')))
			.filter((at) => !Number.isNaN(at));
		const date = made.length
			? new Intl.DateTimeFormat(getLocale(), { day: 'numeric', month: 'long' }).format(
					Math.max(...made)
				)
			: null;
		if (running) {
			if (!date) return null;
			return activePhase(observed?.phases ?? [])?.phase_key === 'report_generation'
				? m.run_see_reporting()
				: m.run_see_preparing({ date });
		}
		if (status.condition === 'error' || observed?.status === 'cancelled') {
			if (date) return m.run_see_stopped({ date });
			const hadResults = history.data?.some(
				(run) =>
					run.status === 'succeeded' &&
					run.phases?.some((phase) => phase.in_run && phase.phase_key === 'indicator_computation')
			);
			return hadResults ? m.run_see_none() : null;
		}
		return missingAnswer(phases) ? m.run_see_partial() : null;
	});

	// --- commands -----------------------------------------------------------------
	async function launch(body: WorkflowStartRequest): Promise<void> {
		if (updating) return;
		updating = true;
		try {
			// The server plans the run from the draft it holds, and the autosave waits a
			// second after an edit: save first, or the run uses the settings before it.
			// Another project open by now has edits of its own, which are not this run's.
			if (projectStore.id === projectId && !(await projectStore.saved())) {
				toast.error(m.run_save_failed());
				return;
			}
			const { data, error } = await startWorkflow(projectId, body);
			if (error || !data) {
				if ((error as { code?: string } | undefined)?.code === 'active_workflow_exists')
					toast.info(m.run_already());
				else toast.error(problemMessage(error, m.run_start_failed()));
				return;
			}
			if (!(data as { workflow_run_id: string }).workflow_run_id) {
				toast.info(m.run_nothing());
				return;
			}
			await queryClient.invalidateQueries({ queryKey: queryKeys.projectWorkflowState(projectId) });
			await queryClient.invalidateQueries({ queryKey: queryKeys.projectWorkspace(projectId) });
		} finally {
			updating = false;
		}
	}

	/** From one phase to the end, every step again. */
	const onward = (start_phase: string, more: WorkflowStartRequest = {}) =>
		launch({
			scope: 'through_descendants',
			start_phase,
			target_phase: 'report_generation',
			recompute_policy: 'always',
			...more
		});

	function update(): Promise<void> {
		if (analysis?.overall_status === 'failed')
			return onward(
				analysis.last_failed_phase ??
					(analysis.map_layers.status !== 'current' ? 'data_preparation' : 'indicator_computation')
			);
		return analysis?.overall_status === 'current' ? onward('data_preparation') : launch({});
	}

	const rerunPhase = (phase: string) =>
		launch({
			scope: 'phase_only',
			start_phase: phase,
			target_phase: phase,
			recompute_policy: 'always'
		});

	async function cancel(): Promise<void> {
		const run = active?.workflow_run_id;
		if (!run || cancelling) return;
		cancelling = true;
		try {
			await cancelRun(run);
			await queryClient.invalidateQueries({ queryKey: queryKeys.projectWorkflowState(projectId) });
		} finally {
			cancelling = false;
		}
	}

	/** Remove one earlier run, or all that can go: true once it is done. The list is read
	 *  again also after a refusal, which means it was out of date. */
	async function removeEarlier(runId?: string): Promise<boolean> {
		const removed = await removeRuns(projectId, runId);
		await queryClient.invalidateQueries({ queryKey: queryKeys.runHistory(projectId) });
		return removed;
	}

	/** Delete what was built, then build it all again. */
	async function rebuild(): Promise<void> {
		if (rebuilding) return;
		rebuilding = true;
		try {
			const { error } = await settled(
				api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: projectId } }
				})
			);
			if (error) {
				toast.error(problemMessage(error, m.run_reset_failed()));
				return;
			}
			await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
			await launch({});
		} finally {
			rebuilding = false;
		}
	}

	// --- what the address asks for --------------------------------------------------
	function strip(param: 'autorun' | 'panel'): void {
		const url = new SvelteURL(page.url.href);
		url.searchParams.delete(param);
		void goto(url, { reset: false, replace: true });
	}

	// Asked for once, on arrival: a reload or Back never opens the panel again.
	$effect(() => {
		if (page.url.searchParams.get('panel') !== 'workflow') return;
		untrack(() => {
			currentRun.open();
			strip('panel');
		});
	});

	let autorunConsumed = false;
	$effect(() => {
		// `1`: the run the project's state asks for; `report`: the report step alone.
		const autorun = page.url.searchParams.get('autorun');
		// Off the address: the next one to arrive is a new request.
		if (autorun === null) autorunConsumed = false;
		if (autorunConsumed || (autorun !== '1' && autorun !== 'report') || projectStore.resuming)
			return;
		const consume = () => {
			autorunConsumed = true;
			untrack(() => strip('autorun'));
		};
		if (offline) {
			consume();
			toast.error(m.run_state_unavailable());
			return;
		}
		// The workspace too: `canLaunch` reads its actions, and arriving from the
		// Overview the other two are already cached while it is still loading.
		if (analysis === undefined || workflowState.data === undefined || workspace.data === undefined)
			return;
		consume();
		if (readiness.complete && canLaunch && !running)
			untrack(() => void (autorun === 'report' ? rerunPhase('report_generation') : update()));
	});

	return {
		projectId,
		get status() {
			return status;
		},
		get phases() {
			return phases;
		},
		get running() {
			return running;
		},
		get notice() {
			return notice;
		},
		get setup() {
			return setup;
		},
		/** The run on screen, or null before the first. */
		get latest() {
			return observed;
		},
		/** The project's runs, newest first. */
		get history() {
			return history.data ?? [];
		},
		viewOfRun,
		get seen() {
			return seen;
		},
		/** Why the results are out of date, and what an update makes again. */
		get changed(): string[] {
			if (running || !analysis || !['stale', 'incomplete'].includes(analysis.overall_status))
				return [];
			const codes = analysis.reasons.length ? analysis.reasons : analysis.results.reason_codes;
			return [codes.map(reasonText).join(' · '), runAffected(analysis)].filter(Boolean);
		},
		/** A phase that would stop in the same way if it ran again, as far as is known. */
		get stuckPhase(): string | null {
			return troubled && !retry ? troubled.key : null;
		},
		/** The phases the active run will reach but has not started. */
		get pendingPhases(): string[] {
			return (active?.phases ?? [])
				.filter((phase) => phase.status === 'ready' || UNSTARTED.has(phase.status))
				.map((phase) => phase.phase_key);
		},
		/** Indicators the next run recomputes, by key or slug. */
		get staleIndicators(): ReadonlySet<string> {
			return stale;
		},
		/** Indicators that failed in the latest run that computed indicators. */
		get failedIndicators(): ReadonlySet<string> {
			return failed;
		},
		get rebuilding() {
			return rebuilding;
		},
		act: (kind: RunActionKind) =>
			kind === 'cancel' ? cancel() : kind === 'report' ? rerunPhase('report_generation') : update(),
		getNewerData: () => onward('data_preparation', { source_update_mode: 'check_for_updates' }),
		rerunPhase,
		removeEarlier,
		rebuild
	};
}
