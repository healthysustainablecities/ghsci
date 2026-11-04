// The words and drawing every run surface shows — the Analysis strip, the run
// card, the top-bar capsule — from one RunProgress. Kept apart from
// lib/workflow/progress.ts so the model stays numbers and this stays copy.
import type { ProgressSegment } from '#lib/components/ui/segmented-progress/index.js';
import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';
import type { RunProgress } from '#lib/workflow/progress.js';
import {
	phaseActivity,
	phaseName,
	phaseShortName,
	runLabel,
	type Condition
} from '#lib/workflow/vocabulary.js';
import { formatElapsed, phaseState, runDuration, showsDuration } from './model';

/** What a surface knows about each phase beyond the model. */
export type RunPhaseInfo = {
	key: string;
	startedAt?: string | null;
	completedAt?: string | null;
	tasksTotal?: number;
	tasksSucceeded?: number;
	/** The running step's name, where the surface has the task rows. */
	stepLabel?: string | null;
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
	/** "11 of 58 done · Grid-cell access…", or a phase's closing words. */
	step: string | null;
	/** "11 of 58 done" alone, for narrow screens. */
	stepShort: string | null;
	/** Since the run's first phase began. */
	elapsed: string | null;
	/** Whole percent, or null while the run has no phases to count. */
	percent: number | null;
	/** The same, written for the UI locale ("47%", "47 %"). */
	percentText: string | null;
	valueText: string;
	segments: ProgressSegment[];
	labels: RunLabel[];
	/** The ISO instant the run began, for "Started 23:05". */
	startedAt: string | null;
};

export function runView(
	progress: RunProgress,
	phases: ReadonlyArray<RunPhaseInfo>,
	now: number,
	{ cancelling = false }: { cancelling?: boolean } = {}
): RunView {
	const info = new Map(phases.map((phase) => [phase.key, phase]));
	const running = progress.segments.find((segment) => segment.state === 'running');
	const next = progress.segments.find((segment) => segment.state === 'queued');
	const started = progress.segments
		.map((segment) => info.get(segment.key)?.startedAt)
		.filter((value): value is string => !!value)
		.sort()[0];

	let headline: string;
	let step: string | null = null;
	let stepShort: string | null = null;
	if (cancelling) headline = m.run_cancelling();
	else if (running) {
		headline = phaseActivity(running.key);
		const phase = info.get(running.key);
		if (phase?.tasksTotal) {
			const done = phase.tasksSucceeded ?? 0;
			const total = phase.tasksTotal;
			stepShort = done < total ? m.run_step({ done, total }) : m.run_publishing();
			step = phase.stepLabel ? `${stepShort} · ${phase.stepLabel}` : stepShort;
		}
	} else if (next && started) {
		headline = phaseActivity(next.key);
		step = m.run_starting();
	} else headline = m.run_waiting();

	const { fraction } = progress;
	const percentText = fraction === null ? null : formatNumber(fraction, { style: 'percent' });
	return {
		headline,
		step,
		stepShort,
		elapsed: started ? formatElapsed(started, now) : null,
		percent: fraction === null ? null : Math.round(fraction * 100),
		percentText,
		valueText: percentText ? m.run_value_text({ percent: percentText }) : headline,
		segments: progress.segments.map((segment) => ({
			fill: segment.fill,
			tone: segment.state === 'stopped' ? 'muted' : segment.state === 'done' ? 'ok' : 'busy',
			// A step can hold the fill still for minutes, and at nothing done there
			// is no fill to animate: the motion says the phase is going.
			motion:
				segment.state !== 'running' || cancelling ? undefined : segment.fill > 0 ? 'live' : 'sweep'
		})),
		labels: progress.segments.map((segment) => {
			const phase = info.get(segment.key);
			let meta = '';
			if (segment.state === 'done')
				meta = formatElapsed(phase?.startedAt, Date.parse(phase?.completedAt ?? '')) ?? '';
			else if (segment.state === 'stopped') meta = runLabel('failed');
			else if (segment.state === 'running')
				meta = phase?.tasksTotal ? `${phase.tasksSucceeded ?? 0}/${phase.tasksTotal}` : '';
			return { key: segment.key, name: phaseName(segment.key), meta, state: segment.state };
		}),
		startedAt: started ?? null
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
	/** For a phone's third of the bar. */
	short: string;
	/** "Up to date", "Out of date"… for a phase at rest; null for one the run does. */
	status: string | null;
	condition: Condition;
	/** Its time, or the running phase's count. */
	meta: string;
	segment: ProgressSegment;
};

const TONES: Record<Condition, ProgressSegment['tone']> = {
	none: 'muted',
	ok: 'ok',
	busy: 'busy',
	attention: 'attention',
	error: 'destructive'
};

const RUN_CONDITIONS: Record<RunLabel['state'], Condition> = {
	done: 'ok',
	running: 'busy',
	queued: 'none',
	stopped: 'error'
};

/** The bar's track in every state: one equal cell per phase, so starting,
 *  running and finishing a run only recolour and refill it. A phase the run
 *  is doing reads from the run; the rest, and every phase at rest, from its
 *  own state. */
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
				short: phaseShortName(phase.key),
				status: null,
				condition: RUN_CONDITIONS[label.state],
				meta: label.meta,
				segment: view.segments[index]
			};
		}
		const state = phaseState(phase);
		const name = phase.label || phaseName(phase.key);
		return {
			key: phase.key,
			name,
			short: phaseShortName(phase.key) || name,
			status: state.label,
			condition: state.condition,
			meta: (showsDuration(phase) && runDuration(phase, now)) || '',
			segment: {
				fill: state.condition === 'none' ? 0 : 1,
				tone: TONES[state.condition]
			}
		};
	});
}
