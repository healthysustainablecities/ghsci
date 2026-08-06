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

/** Human label for an executing phase. '' when nothing maps — callers that
 * need a fallback use `|| '…'` (NOT `??`: '' is not nullish, and that bug
 * rendered a blank detail line under "Running…").
 *
 * `report_generation` used to be folded into "Computing indicators"; it now says
 * what it is doing, because the workflow bar has always listed it as its own
 * phase and the two surfaces disagreed. */
export function phaseLabel(phaseKey: string | null | undefined): string {
	return phaseActivity(phaseKey);
}

export function progressPct(done: number, total: number): number {
	return total > 0 ? Math.round((done / total) * 100) : 0;
}
