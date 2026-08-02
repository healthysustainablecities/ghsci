// The one place internal phase names meet users, and the one spelling of
// "which phase is executing". Three drifted copies of each existed; the
// analysis page's had already lost 'cancelling'.
import type { WorkflowPhase } from '$lib/api/workflow';

const EXECUTING = new Set(['ready', 'running', 'cancelling']);

export function activePhase(phases: readonly WorkflowPhase[]): WorkflowPhase | null {
	return phases.find((phase) => EXECUTING.has(phase.status)) ?? null;
}

/** Human label for an executing phase. '' when nothing maps — callers that
 * need a fallback use `|| '…'` (NOT `??`: '' is not nullish, and that bug
 * rendered a blank detail line under "Running…"). */
export function phaseLabel(phaseKey: string | null | undefined): string {
	if (phaseKey === 'indicator_computation' || phaseKey === 'report_generation') {
		return 'Computing indicators';
	}
	if (phaseKey === 'data_preparation') return 'Building input layers';
	return '';
}

export function progressPct(done: number, total: number): number {
	return total > 0 ? Math.round((done / total) * 100) : 0;
}
