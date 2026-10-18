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
	/** "Step 12 of 58 · Grid-cell access…", or a phase's closing words. */
	step: string | null;
	/** "Step 12 of 58" alone, for narrow screens. */
	stepShort: string | null;
	/** Since the run's first phase began. */
	elapsed: string | null;
	left: string;
	leftShort: string;
	/** Whole percent, or null without an estimate. */
	percent: number | null;
	/** The same, written for the UI locale ("47%", "47 %"). */
	percentText: string | null;
	valueText: string;
	segments: ProgressSegment[];
	labels: RunLabel[];
	/** The ISO instant the run began, for "Started 23:05". */
	startedAt: string | null;
	/** Run-wide progress is a guess no better than the step tally. */
	estimated: boolean;
};

function minutesLeft(seconds: number, short: boolean): string {
	if (seconds >= 90) {
		const count = Math.round(seconds / 60);
		return short ? m.run_left_short_minutes({ count }) : m.run_left_minutes({ count });
	}
	if (!short && seconds >= 40) return m.run_left_minute();
	return short ? m.run_left_short_under_minute() : m.run_left_under_minute();
}

export function runView(
	progress: RunProgress,
	phases: ReadonlyArray<RunPhaseInfo>,
	now: number,
	{ cancelling = false }: { cancelling?: boolean } = {}
): RunView {
	const info = new Map(phases.map((phase) => [phase.key, phase]));
	const estimated = progress.fraction !== null;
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
			const done = Math.min((phase.tasksSucceeded ?? 0) + 1, phase.tasksTotal);
			stepShort = m.run_step({ done, total: phase.tasksTotal });
			step = phase.stepLabel ? `${stepShort} · ${phase.stepLabel}` : stepShort;
		}
	} else if (next && started) {
		headline = phaseActivity(next.key);
		step = m.run_starting();
	} else headline = m.run_waiting();

	let left: string;
	let leftShort: string;
	// A run being cancelled has no time left to give.
	if (cancelling) {
		left = '';
		leftShort = '';
	} else if (progress.overEstimate) {
		left = m.run_finishing();
		leftShort = m.run_finishing_short();
	} else if (progress.secondsLeft !== null) {
		left = minutesLeft(progress.secondsLeft, false);
		leftShort = minutesLeft(progress.secondsLeft, true);
	} else {
		left = m.run_no_estimate();
		leftShort = m.run_no_estimate_short();
	}

	const percent = estimated ? Math.round((progress.fraction as number) * 100) : null;
	const percentText = formatNumber(progress.fraction ?? 0, { style: 'percent' });
	return {
		headline,
		step,
		stepShort,
		elapsed: started ? formatElapsed(started, now) : null,
		left,
		leftShort,
		percent,
		percentText: estimated ? percentText : null,
		valueText: !left
			? headline
			: estimated
				? m.run_value_text({ percent: percentText, left })
				: left,
		// Equal widths: the model's weights are times, and a phase's last time can
		// be 2 s beside a report's 168 s, too narrow for its name. Time still sets
		// each fill, the run's percent and the time left.
		segments: progress.segments.map((segment) => ({
			weight: 1,
			fill: segment.fill,
			tone: segment.state === 'stopped' ? 'muted' : segment.state === 'done' ? 'ok' : 'busy',
			motion:
				segment.state !== 'running' || cancelling
					? undefined
					: !estimated
						? 'sweep'
						: segment.parked
							? 'parked'
							: 'live'
		})),
		labels: progress.segments.map((segment) => {
			const phase = info.get(segment.key);
			let meta = '';
			if (segment.state === 'done')
				meta = formatElapsed(phase?.startedAt, Date.parse(phase?.completedAt ?? '')) ?? '';
			else if (segment.state === 'stopped') meta = runLabel('failed');
			else if (segment.state === 'running')
				meta = estimated
					? formatNumber(segment.fill, { style: 'percent' })
					: phase?.tasksTotal
						? `${phase.tasksSucceeded ?? 0}/${phase.tasksTotal}`
						: '';
			return { key: segment.key, name: phaseName(segment.key), meta, state: segment.state };
		}),
		startedAt: started ?? null,
		estimated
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
	/** Its time, or the running phase's share. */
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
				weight: 1,
				fill: state.condition === 'none' ? 0 : 1,
				tone: TONES[state.condition]
			}
		};
	});
}
