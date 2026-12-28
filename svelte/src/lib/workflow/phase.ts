// The one spelling of "which phase is executing". Phase words are in ./vocabulary.
import type { WorkflowPhase } from '#lib/api/workflow.js';

const EXECUTING = new Set(['ready', 'running', 'cancelling']);

export const isExecuting = (phase: { status: string }): boolean => EXECUTING.has(phase.status);

export function activePhase(phases: readonly WorkflowPhase[]): WorkflowPhase | null {
	return phases.find(isExecuting) ?? null;
}

export function progressPct(done: number, total: number): number {
	return total > 0 ? Math.round((done / total) * 100) : 0;
}
