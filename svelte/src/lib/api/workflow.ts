// One command replaces browser-owned chaining.
//
// The page used to POST, watch for the run to finish, then POST again — which
// meant closing the tab between the two left the project half-built with
// nobody to resume it. The server now owns the sequence: this sends what the
// user wants and the workflow decides which phases that implies.
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';

export type WorkflowScope = 'required' | 'phase_only' | 'through_descendants';

export type WorkflowPhase = {
	id: string;
	phase_key: string;
	position: number;
	status: string;
	tasks_total: number;
	tasks_succeeded: number;
	warning_count: number;
	error: string | null;
	freshness: string;
};

export type WorkflowState = {
	workflow_run_id: string;
	status: string;
	phases: WorkflowPhase[];
	error?: string | null;
};

/** Statuses after which nothing more will happen without another request. */
const TERMINAL = new Set(['succeeded', 'failed', 'cancelled']);

export function isWorkflowTerminal(status: string | undefined): boolean {
	return status !== undefined && TERMINAL.has(status);
}

export async function startWorkflow(
	projectId: string,
	body: { scope?: WorkflowScope; start_phase?: string; force?: boolean } = {}
) {
	return api.POST('/api/v1/projects/{project_id}/workflow-runs', {
		params: { path: { project_id: projectId } },
		// target_phase and stop_after_phase have server defaults but the generated
		// client types them required, so they are stated rather than omitted.
		body: {
			scope: 'required',
			target_phase: 'indicator_computation',
			stop_after_phase: false,
			force: false,
			...body
		}
	});
}

/** Poll one workflow until it stops.
 *
 *  Reads durable state rather than accumulating deltas: a client that
 *  reconnects, or was never connected, gets the same answer as one that watched
 *  throughout — which is the property that makes closing the tab harmless. */
export function workflowStateQuery(workflowRunId: () => string | null) {
	return createQuery<WorkflowState | null>(() => ({
		queryKey: ['workflow-run', workflowRunId()],
		enabled: workflowRunId() !== null,
		refetchInterval: (query: { state: { data?: WorkflowState | null } }) =>
			isWorkflowTerminal(query.state.data?.status) ? false : 1500,
		queryFn: async (): Promise<WorkflowState | null> => {
			const id = workflowRunId();
			if (!id) return null;
			const { data, error } = await api.GET('/api/v1/workflow-runs/{workflow_run_id}', {
				params: { path: { workflow_run_id: id } }
			});
			if (error || !data) return null;
			return data as WorkflowState;
		}
	}));
}
