// The words every run surface shows — the chip and its summary — from one
// RunProgress. Kept apart from lib/workflow/progress.ts so the model stays
// numbers and this stays copy.
import * as m from '#lib/paraglide/messages.js';
import type { RunProgress } from '#lib/workflow/progress.js';
import { phaseActivity, phaseName, runLabel, type Condition } from '#lib/workflow/vocabulary.js';
import { formatElapsed, phaseState, runDuration, showsDuration } from './model';

/** What a surface knows about each phase beyond the model. */
export type RunPhaseInfo = {
	key: string;
	startedAt?: string | null;
	completedAt?: string | null;
	stepsTotal?: number;
	stepsDone?: number;
};

export type RunLabel = {
	key: string;
	name: string;
	meta: string;
	state: RunProgress['segments'][number]['state'];
};

export type RunView = {
	/** "Computing indicators" — the one part announced to screen readers. */
	headline: string;
	/** "11 of 58 done", or "Publishing results" once every step is. */
	stepShort: string | null;
	/** Whole percent, or null while the run has no phases to count. */
	percent: number | null;
	labels: RunLabel[];
};

export function runView(
	progress: RunProgress,
	phases: ReadonlyArray<RunPhaseInfo>,
	{ cancelling = false }: { cancelling?: boolean } = {}
): RunView {
	const info = new Map(phases.map((phase) => [phase.key, phase]));
	const running = progress.segments.find((segment) => segment.state === 'running');
	const next = progress.segments.find((segment) => segment.state === 'queued');
	const started = progress.segments.some((segment) => !!info.get(segment.key)?.startedAt);

	let headline: string;
	let stepShort: string | null = null;
	if (cancelling) headline = m.run_cancelling();
	else if (running) {
		headline = phaseActivity(running.key);
		const phase = info.get(running.key);
		if (phase?.stepsTotal) {
			const done = phase.stepsDone ?? 0;
			const total = phase.stepsTotal;
			stepShort = done < total ? m.run_step({ done, total }) : m.run_publishing();
		}
	} else if (next && started) headline = phaseActivity(next.key);
	else headline = m.run_waiting();

	const { fraction } = progress;
	return {
		headline,
		stepShort,
		percent: fraction === null ? null : Math.round(fraction * 100),
		labels: progress.segments.map((segment) => {
			const phase = info.get(segment.key);
			let meta = '';
			if (segment.state === 'done')
				meta = formatElapsed(phase?.startedAt, Date.parse(phase?.completedAt ?? '')) ?? '';
			else if (segment.state === 'stopped') meta = runLabel('failed');
			else if (segment.state === 'running')
				meta = phase?.stepsTotal ? `${phase.stepsDone ?? 0}/${phase.stepsTotal}` : '';
			return { key: segment.key, name: phaseName(segment.key), meta, state: segment.state };
		})
	};
}

/** A phase as the bar's track reads it. */
export type TrackPhase = {
	key: string;
	label?: string;
	status: string;
	freshness?: string;
	startedAt?: string | null;
	completedAt?: string | null;
};

export type TrackCell = {
	key: string;
	name: string;
	/** "Up to date", "Out of date"… for a phase at rest; null for one the run does. */
	status: string | null;
	condition: Condition;
	/** Its time, or the running phase's count. */
	meta: string;
};

const RUN_CONDITIONS: Record<RunLabel['state'], Condition> = {
	done: 'ok',
	running: 'busy',
	queued: 'none',
	stopped: 'error'
};

/** The summary's rows in every state, one per phase. A phase the run is doing
 *  reads from the run; the rest, and every phase at rest, from its own state. */
export function barTrack(
	phases: ReadonlyArray<TrackPhase>,
	view: RunView | null,
	now: number
): TrackCell[] {
	return phases.map((phase) => {
		const index = view ? view.labels.findIndex((label) => label.key === phase.key) : -1;
		if (view && index >= 0) {
			const label = view.labels[index];
			return {
				key: phase.key,
				name: label.name,
				status: null,
				condition: RUN_CONDITIONS[label.state],
				meta: label.meta
			};
		}
		const state = phaseState(phase);
		const name = phase.label || phaseName(phase.key);
		return {
			key: phase.key,
			name,
			status: state.label,
			condition: state.condition,
			meta: (showsDuration(phase) && runDuration(phase, now)) || ''
		};
	});
}
