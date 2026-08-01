// Launch the single next run to move a project one step toward `current`: the server
// (reconcileAnalysis) picks the kind — `data_preparation` when map layers are stale, else
// compute (`indicator_computation`). Optimistically flips `activeRun` so the UI reacts before the
// POST returns, and rolls that back on a no-op/failure. The mechanics live here ONCE; the
// dashboard frontier buttons and the /indicators Compute button both call it, then map the
// result to their own messaging (toast vs inline error vs apply→indicator chaining).
import { activeRun } from '$lib/stores/activeRun.svelte';
import { reconcileAnalysis, analysisNeedsUpdate, type AnalysisState } from '$lib/api/analysis';
import { problemMessage } from '$lib/api/submit';

export type AdvanceResult =
	| { ok: true; started: 'data_preparation' | 'indicator_computation' } // run launched + tracked
	| { ok: true; started: null; reason: 'up_to_date' | 'incomplete' } // nothing to launch
	| { ok: false; message: string };

export async function advanceProject(
	projectId: string,
	config: unknown,
	analysis: AnalysisState | undefined
): Promise<AdvanceResult> {
	// Predict the kind for the optimistic pill ONLY when a run will actually launch — else
	// flipping to running and snapping back on the no-op reply is the flicker.
	if (analysisNeedsUpdate(analysis)) {
		activeRun.begin(
			analysis?.map_layers.status === 'current' ? 'indicator_computation' : 'data_preparation',
			projectId
		);
	}
	const { data, error } = await reconcileAnalysis(projectId, config);
	if (error || !data) {
		activeRun.clear();
		return { ok: false, message: problemMessage(error, 'Could not start the run.') };
	}
	const { run_id, run_kind, status } = data as {
		run_id: string | null;
		run_kind: 'data_preparation' | 'indicator_computation' | null;
		status: string;
	};
	if (run_id && run_kind) {
		activeRun.track(run_id, run_kind, projectId);
		return { ok: true, started: run_kind };
	}
	activeRun.clear();
	return { ok: true, started: null, reason: status === 'incomplete' ? 'incomplete' : 'up_to_date' };
}
