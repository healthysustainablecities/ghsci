// The one spelling of "which phase is executing". Three drifted copies existed;
// the analysis page's had already lost 'cancelling'.
//
// Phase WORDS moved to ./vocabulary — they belong with the status words they are
// read beside, and keeping the noun ("Prepare data") away from the gerund
// ("Preparing data") is what let three spellings of each appear.
import type { WorkflowPhase } from '$lib/api/workflow';
import { phaseActivity } from './vocabulary';

const EXECUTING = new Set(['ready', 'running', 'cancelling']);

export function activePhase(phases: readonly WorkflowPhase[]): WorkflowPhase | null {
	return phases.find((phase) => EXECUTING.has(phase.status)) ?? null;
}

export function progressPct(done: number, total: number): number {
	return total > 0 ? Math.round((done / total) * 100) : 0;
}
