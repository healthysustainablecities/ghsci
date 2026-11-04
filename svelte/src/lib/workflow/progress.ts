// One run-wide progress figure, counted in steps.
//
// The bar names steps ("5 of 11 done"), so it measures steps: a phase fills by
// the share of its steps finished, and the run is the average of its phases,
// the equal cells the bar draws. The fill, the percent and the count are one
// number, on a first run too. An estimate from earlier runs cannot be that: a
// cached run of a phase takes a hundredth of a cold one, and a percent paced by
// it strayed 50 points from the steps. A long step holds the fill still; its
// name and the clock say the run is going.
//
// Pure: everything it needs is on the phases.
import type { WorkflowPhase } from '#lib/api/workflow.js';

/** What the model reads from a phase. The API summary and the analysis view
 *  both carry it. */
export type CountedPhase = {
	key: string;
	status: string;
	startedAt?: string | null;
	tasksTotal?: number;
	tasksSucceeded?: number;
	/** False for a phase shown from an earlier run, or a placeholder: not work
	 *  this run does. Absent counts as in the run. */
	inRun?: boolean;
};

export type SegmentState = 'done' | 'running' | 'queued' | 'stopped';

export type RunSegment = {
	key: string;
	/** 0–1. Never 1 before the phase has really ended. */
	fill: number;
	state: SegmentState;
};

export type RunProgress = {
	segments: RunSegment[];
	/** 0–1 of the whole run, or null while it has no phases to count. */
	fraction: number | null;
};

/** Every step finished, results still publishing (up to minutes of tiles): the
 *  most a phase, or the run, reads before it has really ended. */
export const HOLD = 0.99;

const DONE = new Set(['succeeded', 'skipped']);
const EXECUTING = new Set(['running', 'cancelling']);
const STOPPED = new Set(['failed', 'cancelled', 'unavailable']);

export function fromSummary(phase: WorkflowPhase): CountedPhase {
	return {
		key: phase.phase_key,
		status: phase.status,
		startedAt: phase.started_at,
		tasksTotal: phase.tasks_total,
		tasksSucceeded: phase.tasks_succeeded,
		inRun: phase.in_run
	};
}

export function runProgress(phases: readonly CountedPhase[]): RunProgress {
	const own = phases.filter((phase) => phase.inRun !== false);
	const segments = own.map((phase): RunSegment => {
		const { key, status, tasksTotal, tasksSucceeded = 0 } = phase;
		const fill = tasksTotal ? Math.min(tasksSucceeded / tasksTotal, HOLD) : 0;
		if (DONE.has(status)) return { key, fill: 1, state: 'done' };
		if (STOPPED.has(status)) return { key, fill, state: 'stopped' };
		return { key, fill, state: EXECUTING.has(status) || phase.startedAt ? 'running' : 'queued' };
	});
	if (segments.length === 0) return { segments, fraction: null };
	const mean = segments.reduce((sum, segment) => sum + segment.fill, 0) / segments.length;
	return { segments, fraction: mean < 1 ? Math.min(mean, HOLD) : 1 };
}
