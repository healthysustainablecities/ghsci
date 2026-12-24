// The run, read-only, for pages that do not own it (Data, Settings): the same
// polls the Analysis page runs (TanStack dedups them), the same reader. Its one
// action goes to the Analysis page, which can run it; Cancel works anywhere.
// No ↻ per phase and no Check for updates: those live on Analysis.
import { goto } from '$app/navigation';
import { analysisStateQuery } from '#lib/api/analysis.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { cancelRun, isWorkflowTerminal, projectWorkflowStateQuery } from '#lib/api/workflow.js';
import {
	buildAnalysisWorkflowView,
	type IndicatorCatalogEntry
} from '#lib/components/analysis/workflowModel.js';
import type { WorkflowBarAction } from '#lib/components/workflow/model.js';
import { projectPath } from '#lib/nav/paths.js';
import * as m from '#lib/paraglide/messages.js';
import { getProjectReadiness } from '#lib/settings/readiness.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { useQueryClient } from '@tanstack/svelte-query';
import { clock } from './clock.svelte';
import { isRunActive, runAffected, type RunNotice, type RunStatusSource } from './runStatus';
import { runCommandLabel } from './vocabulary';

// The summary's rows are phases, not steps: no catalog to name them.
const NO_CATALOG: ReadonlyMap<string, IndicatorCatalogEntry> = new Map();

export function createGlobalRunStatus(projectId: () => string | null): RunStatusSource {
	const queryClient = useQueryClient();
	const workflowState = projectWorkflowStateQuery(projectId);
	const analysisState = analysisStateQuery(() => projectId() ?? '');
	const workflowFailure = lastFailure(workflowState);
	const analysisFailure = lastFailure(analysisState);
	const workflow = $derived(workflowState.data ?? null);
	const analysis = $derived(analysisState.data);
	const active = $derived(workflow && !isWorkflowTerminal(workflow.status) ? workflow : null);
	const running = $derived(isRunActive(analysis, workflow));
	const readiness = $derived(getProjectReadiness(projectStore.config));
	const phases = $derived(
		buildAnalysisWorkflowView({
			workflow,
			detail: null,
			analysis,
			indicatorCatalog: NO_CATALOG,
			topics: [],
			updating: false,
			running
		}).timeline
	);
	// Until both polls answer the reader knows nothing: no "Not run yet", and no
	// Run analysis a click could start on a project that is up to date.
	const loaded = $derived(analysisState.data !== undefined && workflowState.data !== undefined);
	let cancelling = $state(false);
	const action = $derived<WorkflowBarAction | null>(
		!loaded
			? null
			: running
				? active
					? {
							label: m.confirm_cancel(),
							kind: 'cancel',
							// As on Analysis: acknowledged until the worker has stopped.
							disabled: cancelling || active.status === 'cancelling'
						}
					: null
				: { label: runCommandLabel(analysis?.overall_status), kind: 'run' }
	);
	// Either poll failing means the server is not answering: the analysis state
	// alone failing would otherwise read as a confident "Not run yet".
	const notice = $derived<RunNotice | null>(
		workflowFailure.current !== null || analysisFailure.current !== null
			? { kind: 'offline', text: m.run_notice_offline() }
			: !loaded
				? { kind: 'loading', text: m.spinner_loading() }
				: workflow?.waiting_reason
					? { kind: 'capacity', text: workflow.waiting_reason }
					: null
	);
	const analysisHref = (query: string) => `${projectPath(projectId() ?? '', 'analysis')}?${query}`;

	async function cancel(): Promise<void> {
		const id = active?.workflow_run_id;
		if (!id || cancelling) return;
		cancelling = true;
		try {
			await cancelRun(id);
			await queryClient.invalidateQueries({
				queryKey: queryKeys.projectWorkflowState(projectId() ?? '')
			});
		} finally {
			cancelling = false;
		}
	}

	return {
		get phases() {
			return phases;
		},
		get running() {
			return running;
		},
		get action() {
			return action;
		},
		get setup() {
			const missing = readiness.missingRequired[0];
			return missing
				? { label: missing.label, href: projectPath(projectId() ?? '', missing.href) }
				: null;
		},
		get notice() {
			return notice;
		},
		get lastStatus() {
			return workflow?.status ?? null;
		},
		get now() {
			return clock.now;
		},
		get affected() {
			return runAffected(analysis);
		},
		onAction: (kind) =>
			kind === 'cancel'
				? cancel()
				: goto(analysisHref(kind === 'report' ? 'autorun=report' : 'autorun=1')),
		onOpenLog: () => void goto(analysisHref('panel=workflow'))
	};
}
