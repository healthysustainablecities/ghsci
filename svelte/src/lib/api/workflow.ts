// One command replaces browser-owned chaining.
//
// The page used to POST, watch for the run to finish, then POST again — which
// meant closing the tab between the two left the project half-built with
// nobody to resume it. The server now owns the sequence: this sends what the
// user wants and the workflow decides which phases that implies.
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { pollInterval } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { problemMessage, settled, throwApiProblem } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';
import { toast } from 'svelte-sonner';
import type { components } from '#lib/api/schema.js';

type WorkflowScope = 'required' | 'phase_only' | 'through_descendants';

export type WorkflowStartRequest = {
	scope?: WorkflowScope;
	start_phase?: string;
	target_phase?: string;
	recompute_policy?: 'if_changed' | 'always';
	/** Select whether data preparation reuses, revalidates, or redownloads sources. */
	source_update_mode?: 'use_available' | 'check_for_updates' | 'force_redownload';
	stop_after_phase?: boolean;
};

// Generated types are the contract: hand-mirrored copies had already drifted
// (they lacked scope/target_phase), and every future route change now fails
// svelte-check instead of silently disagreeing.
export type WorkflowState = components['schemas']['WorkflowStateResponse'];
export type WorkflowPhase = components['schemas']['PhaseSummary'];

/** Statuses after which nothing more will happen without another request. */
const TERMINAL = new Set(['succeeded', 'failed', 'cancelled']);

export function isWorkflowTerminal(status: string | undefined): boolean {
	return status !== undefined && TERMINAL.has(status);
}

export async function startWorkflow(projectId: string, body: WorkflowStartRequest = {}) {
	return settled(
		api.POST('/api/v1/projects/{project_id}/workflow-runs', {
			params: {
				path: { project_id: projectId },
				// One key per COMMAND, minted here rather than by the caller: a
				// double-submit — the impatient second click, a retried request — then
				// replays the first answer instead of colliding with it and coming back as
				// a 409 the user has to interpret. The server already fingerprints the
				// body against the key, so a genuinely different command still gets
				// planned.
				header: { 'Idempotency-Key': crypto.randomUUID() }
			},
			// target_phase and stop_after_phase have server defaults but the generated
			// client types them required, so they are stated rather than omitted.
			body: {
				scope: 'required',
				// The complete lifecycle target. Were report generation unavailable, the
				// server would fall back to the furthest available phase.
				target_phase: 'report_generation',
				stop_after_phase: false,
				recompute_policy: 'if_changed',
				source_update_mode: 'use_available',
				...body
			}
		})
	);
}

export async function cancelWorkflow(workflowRunId: string) {
	return settled(
		api.POST('/api/v1/workflow-runs/{workflow_run_id}/cancel', {
			params: { path: { workflow_run_id: workflowRunId } }
		})
	);
}

/** Cancel a run, toasting the server's reason when it refuses. */
export async function cancelRun(workflowRunId: string): Promise<void> {
	const { error } = await cancelWorkflow(workflowRunId);
	if (error) toast.error(problemMessage(error, m.run_cancel_failed()));
}

/** Remove one earlier run from the history, or every one that can go. */
export async function removeRuns(projectId: string, workflowRunId?: string): Promise<boolean> {
	const { error } = await settled(
		workflowRunId
			? api.DELETE('/api/v1/workflow-runs/{workflow_run_id}', {
					params: { path: { workflow_run_id: workflowRunId } }
				})
			: api.DELETE('/api/v1/projects/{project_id}/workflow-runs', {
					params: { path: { project_id: projectId } }
				})
	);
	if (error) toast.error(problemMessage(error, m.run_remove_failed()));
	return !error;
}

/** Active workflow, or the latest completed workflow, for a project.
 *
 * The single always-on source of truth: reattachment after reload, the live
 * status bar, and the durable timeline when nothing runs. Summary only — task
 * counts, no task rows; the run panel's detail query carries those.
 *
 * Polling stops at terminal (the row is immutable; a start/cancel invalidates
 * the key), and errors surface as `isError` instead of collapsing into the
 * same null as "no workflow" — a 503 must not render as a confident
 * "Not started" with an enabled run button. */
export function projectWorkflowStateQuery(projectId: () => string | null) {
	return createQuery<WorkflowState | null>(() => {
		const id = projectId();
		return {
			...projectWorkflowStateOptions(id ?? ''),
			enabled: !!id,
			refetchInterval: pollInterval<WorkflowState | null>((current) =>
				!current || isWorkflowTerminal(current.status) ? false : 1500
			),
			// A run is followed from a background tab too: its title, icon and the
			// notification at the end all read this poll. The browser slows hidden
			// timers on its own.
			refetchIntervalInBackground: true
		};
	});
}

export function projectWorkflowStateOptions(projectId: string) {
	return {
		queryKey: queryKeys.projectWorkflowState(projectId),
		queryFn: async (): Promise<WorkflowState | null> => {
			const { data, error, response } = await api.GET(
				'/api/v1/projects/{project_id}/workflow-state',
				{ params: { path: { project_id: projectId } } }
			);
			if (error) throwApiProblem(error, response);
			return data ?? null;
		}
	};
}

/** Full per-task detail for one workflow — the opened run panel's query.
 *
 * `enabled` gates on the run panel being open, so the task rows are
 * fetched and polled only while someone is looking at them. */
export function workflowRunDetailQuery(workflowRunId: () => string | null, open: () => boolean) {
	return createQuery<WorkflowState | null>(() => {
		const id = workflowRunId();
		return {
			queryKey: queryKeys.workflowRun(id ?? ''),
			enabled: !!id && open(),
			refetchInterval: pollInterval<WorkflowState | null>((run) =>
				isWorkflowTerminal(run?.status) ? false : 1500
			),
			queryFn: async (): Promise<WorkflowState | null> => {
				if (!id) return null;
				const { data, error, response } = await api.GET('/api/v1/workflow-runs/{workflow_run_id}', {
					params: { path: { workflow_run_id: id } }
				});
				if (error) throwApiProblem(error, response);
				return data ?? null;
			}
		};
	});
}
