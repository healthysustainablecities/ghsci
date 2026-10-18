// One run-wide progress figure, weighted by time.
//
// The phases count different things — source steps, indicators, one report —
// so a tally of tasks says 44 % while a single step runs for four minutes, 100 %
// while tiles still bake, and 0 % for the whole report. Time is the unit they
// share: each phase weighs what it takes for this project (`expected_seconds`,
// the median of its last three runs), and fills by its own elapsed time against
// that.
//
// Pure: the reading clock is a parameter, so the tests replay a real run.
import type { WorkflowPhase } from '#lib/api/workflow.js';

/** What the model reads from a phase. The API summary and the analysis view
 *  both carry it. */
export type TimedPhase = {
	key: string;
	status: string;
	startedAt?: string | null;
	completedAt?: string | null;
	/** How long the phase takes here (median of its last three runs); null when
	 *  it never ran here. */
	expectedSeconds?: number | null;
	/** False for a phase shown from an earlier run, or a placeholder: not work
	 *  this run does. Absent counts as in the run. */
	inRun?: boolean;
};

export type SegmentState = 'done' | 'running' | 'queued' | 'stopped';

export type RunSegment = {
	key: string;
	/** Its share of the run's figures: the phase's expected seconds, or 1 when
	 *  unknown. Not a width: the bar draws every phase the same width. */
	weight: number;
	/** 0–1. Never 1 before the phase has really ended. */
	fill: number;
	state: SegmentState;
	/** Running past its estimate: held short of full until it ends. */
	parked: boolean;
};

export type RunProgress = {
	segments: RunSegment[];
	/** 0–1 of the whole run, or null without an estimate (a first run). */
	fraction: number | null;
	/** Rounded by the reader; null without an estimate or once past it. */
	secondsLeft: number | null;
	/** The last phase has run past its estimate. */
	overEstimate: boolean;
};

/** A running phase never fills past this before it ends. */
export const PARK = 0.95;
/** Nor is it ever said to need less than this, while it still runs. */
const FLOOR_SECONDS = 20;

const DONE = new Set(['succeeded', 'skipped']);
const EXECUTING = new Set(['running', 'cancelling']);
const STOPPED = new Set(['failed', 'cancelled', 'unavailable']);

export function fromSummary(phase: WorkflowPhase): TimedPhase {
	return {
		key: phase.phase_key,
		status: phase.status,
		startedAt: phase.started_at,
		completedAt: phase.completed_at,
		expectedSeconds: phase.expected_seconds,
		inRun: phase.in_run
	};
}

export function runProgress(phases: readonly TimedPhase[], now: number): RunProgress {
	const own = phases.filter((phase) => phase.inRun !== false);
	// One phase without history leaves the weights a guess, and a guessed time
	// left is worse than none: the bar says so and shows the step tally instead.
	const estimated = own.length > 0 && own.every((phase) => (phase.expectedSeconds ?? 0) > 0);
	let filled = 0;
	let total = 0;
	let left = 0;
	let overEstimate = false;
	const segments = own.map((phase, index): RunSegment => {
		const weight = estimated ? (phase.expectedSeconds as number) : 1;
		const started = phase.startedAt ? Date.parse(phase.startedAt) : NaN;
		const ended = phase.completedAt ? Date.parse(phase.completedAt) : now;
		const elapsed = Number.isNaN(started) ? 0 : Math.max(0, (ended - started) / 1000);
		const share = estimated ? Math.min(elapsed / weight, PARK) : 0;
		let state: SegmentState;
		let fill = 0;
		if (DONE.has(phase.status)) {
			state = 'done';
			fill = 1;
		} else if (STOPPED.has(phase.status)) {
			state = 'stopped';
			fill = share;
		} else if (EXECUTING.has(phase.status) || !Number.isNaN(started)) {
			state = 'running';
			fill = share;
			const later = own.slice(index + 1).some((next) => !DONE.has(next.status));
			if (estimated && elapsed > weight && !later) overEstimate = true;
			left += Math.max(weight - elapsed, FLOOR_SECONDS);
		} else {
			state = 'queued';
			left += weight;
		}
		filled += fill * weight;
		total += weight;
		return { key: phase.key, weight, fill, state, parked: state === 'running' && share >= PARK };
	});
	const active = segments.some(
		(segment) => segment.state === 'running' || segment.state === 'queued'
	);
	return {
		segments,
		fraction: estimated && total > 0 ? filled / total : null,
		secondsLeft: estimated && active && !overEstimate ? left : null,
		overEstimate
	};
}
