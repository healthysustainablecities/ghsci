import { useQueryClient, type QueryClient } from '@tanstack/svelte-query';
import { refetchFailedReads } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { isWorkflowTerminal, type WorkflowState } from '#lib/api/workflow.js';
import { activePhase } from '#lib/workflow/phase.js';

/** Read again all that a phase of a run can change, and whatever it refused meanwhile.
 *  Results and tiles are not here: they are named by what they are made from, so a new
 *  generation is a new key. */
export async function invalidateAfterPhase(
	queryClient: QueryClient,
	projectId: string
): Promise<void> {
	await Promise.all([
		...[
			queryKeys.projectWorkspace(projectId),
			queryKeys.analysisState(projectId),
			queryKeys.layers(projectId),
			queryKeys.projectIndicators(projectId),
			queryKeys.projectSources(projectId),
			queryKeys.citySummaries(projectId),
			queryKeys.areaSummaries(projectId),
			queryKeys.accessViews(projectId),
			queryKeys.projectAttributions(projectId),
			queryKeys.regionLayers(projectId),
			queryKeys.runHistory(projectId)
		].map((queryKey) => queryClient.invalidateQueries({ queryKey })),
		refetchFailedReads(queryClient)
	]);
}

/** Refreshes the project's data each time a phase of a run it has seen going ends, the
 *  last one included. Mounted once, by the top bar, which every project page carries.
 *  Call during component init. */
export function refreshAfterPhases(
	projectId: () => string | null,
	workflow: () => WorkflowState | null | undefined
): void {
	const queryClient = useQueryClient();
	let watched: { project: string; run: string; phase: string | undefined } | null = null;
	$effect(() => {
		const run = workflow();
		const id = projectId();
		// undefined: not read yet, which says nothing. null: the project has no run.
		if (run === undefined || !id) return;
		const ended = !run || isWorkflowTerminal(run.status);
		const phase = activePhase(run?.phases ?? [])?.phase_key;
		// Another run in its place means the one watched ended between two polls. A run
		// first seen after its end changed nothing under this page.
		const changed =
			watched?.project === id &&
			(ended || watched.run !== run?.workflow_run_id || watched.phase !== phase);
		watched = ended ? null : { project: id, run: run!.workflow_run_id, phase };
		if (changed) void invalidateAfterPhase(queryClient, id);
	});
}
