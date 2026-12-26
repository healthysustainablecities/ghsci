// Words and semantics live in #lib/workflow/vocabulary, paint in
// #lib/components/ui/status-pill; this module owns only the view types and the
// one rule for WHICH axis a phase row is showing.
import type { TopicCard } from '#lib/components/indicators/families.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import {
	type Condition,
	freshnessLabel,
	runLabel,
	statusCondition
} from '#lib/workflow/vocabulary.js';

type WorkflowPhaseAction = {
	label: string;
	disabled?: boolean;
	/** What running only this phase leaves to do, or why it cannot run. */
	hint?: string;
};

export type WorkflowBarAction = {
	label: string;
	kind: 'run' | 'cancel';
	disabled?: boolean;
};

export type WorkflowPhaseView = {
	key: string;
	/** The phase run its diagnostics are asked for by; absent until it has run. */
	runId?: string;
	label: string;
	status: string;
	freshness?: string;
	stepsTotal?: number;
	stepsDone?: number;
	warningCount?: number;
	error?: string | null;
	/** ISO instants the phase began and stopped executing; each absent until it
	 *  happens. Same pair as a task carries — {@link runDuration} reads either. */
	startedAt?: string | null;
	completedAt?: string | null;
	/** Planned by the run being shown, not history beside it. */
	inRun?: boolean;
	tasks?: ReadonlyArray<WorkflowTaskView>;
	action?: WorkflowPhaseAction | null;
};

export type WorkflowTaskView = {
	key: string;
	label: string;
	status: string;
	kind?: string;
	attempt?: number;
	startedAt?: string | null;
	completedAt?: string | null;
	error?: string | null;
	download?: TaskDownloadView | null;
	/** Bytes the step fetched, from its transfer counters once it ended. */
	bytesDownloaded?: number | null;
	/** Where a data-preparation step sits in the panel, or the indicator family
	 *  (Settings' families) an indicator step belongs to. */
	group?: TaskGroup | IndicatorFamily;
	/** The source a queued step cannot start without, while it is not there. */
	waitingOn?: string | null;
	/** Done without fetching or building anything: its result was already here.
	 *  The same for every source, a download or a satellite layer. */
	reused?: boolean;
	/** Looking for newer data moved the step's source to a newer snapshot
	 *  (the runner's `source_pin_moved` counter). */
	pinMoved?: boolean;
};

/** Data preparation reads as two stages, as a run does in a pipeline tool: what is
 *  fetched from outside (the boundary, the downloads, the satellite images), then
 *  what the app makes from it. */
export type TaskGroup = 'get' | 'build';

/** An indicator step's topic card, as Settings › Indicators groups them. */
export type IndicatorFamily = TopicCard;

/** How much of the source download a task waits on has arrived. `bytesTotal`
 *  is null when the server did not say how big the file is. */
type TaskDownloadView = { bytesDone: number; bytesTotal: number | null };

const SETTLED_TASK = new Set(['succeeded', 'failed', 'cancelled', 'skipped']);

/** The download a task is still waiting on, or null once it has arrived, the
 *  task has settled, or there was none. A finished download stays on the row
 *  while the step goes on to read it, so arrival ends the display, not the
 *  task. */
export function downloadInFlight(task: {
	status: string;
	download?: TaskDownloadView | null;
}): TaskDownloadView | null {
	const download = task.download;
	if (!download || SETTLED_TASK.has(task.status)) return null;
	if (download.bytesTotal !== null && download.bytesDone >= download.bytesTotal) return null;
	return download;
}

/** Whole percent arrived, or null when the size is unknown. */
export function downloadPercent(download: TaskDownloadView): number | null {
	if (!download.bytesTotal) return null;
	return Math.min(100, Math.floor((download.bytesDone / download.bytesTotal) * 100));
}

const megabytes = (bytes: number) => `${Math.round(bytes / 1_000_000)} MB`;

/** "120 / 385 MB", or "120 MB" when the size is unknown. Decimal megabytes,
 *  the unit download sites quote. */
export function downloadAmount(download: TaskDownloadView): string {
	return download.bytesTotal
		? `${Math.round(download.bytesDone / 1_000_000)} / ${megabytes(download.bytesTotal)}`
		: megabytes(download.bytesDone);
}

export type TaskIcon =
	| 'done'
	| 'running'
	| 'download'
	| 'queued'
	| 'waiting'
	| 'cached'
	| 'failed'
	| 'skipped'
	| 'cancelled';

/** One row of the task list: an icon, the right-aligned status text, and the
 *  percent for a download bar when one is arriving. */
export function taskStatus(
	task: {
		status: string;
		waitingOn?: string | null;
		download?: TaskDownloadView | null;
		bytesDownloaded?: number | null;
		attempt?: number;
		reused?: boolean;
		pinMoved?: boolean;
	} & Timed,
	now: number,
	/** The step's phase has stopped (`phaseHalted`): nothing in it runs or will. */
	halted = false
): { icon: TaskIcon; text: string; percent?: number | null } {
	// A stopped phase runs nothing: a step it left marked as running stopped with
	// it (its clock would count on for ever), and one that never started will not.
	// It did not fail: the red cross stays the mark of the step that did.
	if (halted && task.status === 'running') return { icon: 'cancelled', text: m.status_stopped() };
	if (halted && (task.status === 'pending' || task.status === 'ready'))
		return { icon: 'skipped', text: m.status_not_run() };
	const arriving = downloadInFlight(task);
	if (arriving) {
		const percent = downloadPercent(arriving);
		const amount = downloadAmount(arriving);
		return {
			icon: 'download',
			text: percent === null ? amount : `${amount} · ${percent}%`,
			percent
		};
	}
	const duration = runDuration(task, now);
	const retry = (task.attempt ?? 0) > 1 ? ` · ${m.step_attempt({ count: task.attempt! })}` : '';
	switch (task.status) {
		case 'running':
			return { icon: 'running', text: (duration ?? m.status_running()) + retry };
		case 'pending':
		case 'ready':
			return task.waitingOn
				? { icon: 'waiting', text: m.step_waiting_on({ source: task.waitingOn }) }
				: { icon: 'queued', text: m.status_queued() };
		case 'succeeded': {
			// Before Unchanged: a moved source may be found in the cache, but it is new here.
			if (task.pinMoved) return { icon: 'done', text: m.step_updated() };
			const bytes = task.bytesDownloaded || task.download?.bytesTotal || task.download?.bytesDone;
			if (!bytes && task.reused) return { icon: 'cached', text: m.step_unchanged() };
			return {
				icon: 'done',
				text:
					[bytes ? megabytes(bytes) : null, duration].filter(Boolean).join(' · ') ||
					m.status_completed()
			};
		}
		case 'failed':
			return { icon: 'failed', text: [m.status_stopped(), duration].filter(Boolean).join(' · ') };
		case 'skipped':
			return { icon: 'skipped', text: m.status_not_run() };
		case 'cancelled':
			return { icon: 'cancelled', text: m.status_cancelled() };
		default:
			return { icon: 'queued', text: task.status };
	}
}

/** A phase row carries two independent facts — what its last execution did, and
 *  whether its output is usable. Which one the user needs depends on the row:
 *  while it is executing, the run; once it has settled, the output — EXCEPT when
 *  the run ended badly, where "Stopped" outranks any verdict about the artefact.
 *
 *  This is a selection, not a translation. The predecessor (`settledPhaseStatus`
 *  on the analysis page) rewrote freshness INTO run-status words so a single
 *  label table could serve both, which is how `current` came to mean "Complete"
 *  here and "Ready" on the dashboard. */
export function phaseState(phase: { status: string; freshness?: string }): {
	label: string;
	condition: Condition;
} {
	// ONE decision: which axis this row is showing. The label table must follow it.
	// It used to pick `status` when there was no freshness but still label from the
	// FRESHNESS table, so a run-status word with no freshness beside it fell through
	// to the raw enum — "Prepare data not_started" on a project whose analysis state
	// had not loaded yet.
	const useRunStatus =
		EXECUTING.has(phase.status) || ABANDONED.has(phase.status) || !phase.freshness;
	const source = useRunStatus ? phase.status : phase.freshness;
	return {
		label: useRunStatus ? runLabel(source) : freshnessLabel(source),
		// A phase that waits for the one before it is not a problem.
		condition: useRunStatus && source === 'blocked' ? 'none' : statusCondition(source)
	};
}

const EXECUTING = new Set(['ready', 'running', 'cancelling']);
const ABANDONED = new Set(['failed', 'cancelled']);

/** Whether a phase has stopped short: its steps neither run nor will. */
export const phaseHalted = (phase: { status: string }): boolean => ABANDONED.has(phase.status);

/** Freshness values that mean there is no output on disk: never produced, or
 *  produced and since invalidated. */
const OUTPUTLESS = new Set(['unavailable', 'missing']);

/** Whether a phase's duration is worth showing beside its status.
 *
 *  A duration answers "how long did this take?", which only means something if
 *  the thing it took that long to make still exists. A phase keeps the
 *  timestamps of whatever ran last even after its output is invalidated, so a
 *  row reading "Unavailable" would trail the runtime of a build that is no
 *  longer there — the two halves of the row contradicting each other.
 *
 *  Follows the same axis choice as {@link phaseState}: while a phase is
 *  executing the duration is the live timer, and on a run that failed or was
 *  cancelled it says how long it got before stopping. Both are facts about the
 *  run rather than claims about an artefact, so both keep their clock. */
export function showsDuration(phase: { status: string; freshness?: string }): boolean {
	if (EXECUTING.has(phase.status) || ABANDONED.has(phase.status)) return true;
	return !phase.freshness || !OUTPUTLESS.has(phase.freshness);
}

/** Elapsed run time as `7s`, `4m 32s`, or `1h 4m` once it has been going an hour.
 *
 * These phases routinely run for tens of minutes, so the hour field is not
 * hypothetical. Sub-second precision is: the value re-renders once a second.
 * Returns null for a phase that has not started, or a clock/timezone skew that
 * puts its start in the future — showing a negative or wildly large duration
 * would be worse than showing none. */
export function formatElapsed(startedAt: string | null | undefined, now: number): string | null {
	if (!startedAt) return null;
	const start = Date.parse(startedAt);
	if (Number.isNaN(start) || Number.isNaN(now)) return null;
	const total = Math.floor((now - start) / 1000);
	if (total < 0) return null;
	const seconds = total % 60;
	const minutes = Math.floor(total / 60) % 60;
	const hours = Math.floor(total / 3600);
	if (hours) return formatDuration({ hours, minutes }, 'minutesDisplay');
	return minutes
		? formatDuration({ minutes, seconds }, 'secondsDisplay')
		: formatDuration({ seconds }, 'secondsDisplay');
}

const durationFormats = new Map<string, Intl.DurationFormat>();

/** "7m 23s" in English, "7min 23s" in Spanish. The smallest unit always shows,
 *  so a zero still prints ("1h 0m", "0s") as the hand-built format did. */
function formatDuration(
	duration: Partial<Record<Intl.DurationFormatUnit, number>>,
	always: 'minutesDisplay' | 'secondsDisplay'
): string {
	const key = `${getLocale()}|${always}`;
	let format = durationFormats.get(key);
	if (!format) {
		format = new Intl.DurationFormat(getLocale(), { style: 'narrow', [always]: 'always' });
		durationFormats.set(key, format);
	}
	return format.format(duration);
}

/** Anything the run panel times: a task, or the phase containing it. */
type Timed = { startedAt?: string | null; completedAt?: string | null };

/** How long it has been running, or how long it took — the same reading either
 *  way, so a row does not change shape the moment it finishes. Null until it
 *  starts: a planned task, or a phase still waiting its turn, has no clock. */
export function runDuration(run: Timed, now: number): string | null {
	if (!run.startedAt) return null;
	return formatElapsed(run.startedAt, run.completedAt ? Date.parse(run.completedAt) : now);
}

/** The wall-clock times behind the duration, for the row's tooltip. The panel is
 *  384px wide — the duration answers "is this stuck?" inline, and the timestamps
 *  that answer "when exactly?" stay out of the way until asked for. */
export function runTimes(run: Timed): string | undefined {
	const clock = (value: string | null | undefined): string | null => {
		if (!value) return null;
		const parsed = new Date(value);
		return Number.isNaN(parsed.getTime()) ? null : parsed.toLocaleTimeString(getLocale());
	};
	const started = clock(run.startedAt);
	if (!started) return undefined;
	const finished = clock(run.completedAt);
	return finished
		? m.step_times_ended({ start: started, end: finished })
		: m.step_times({ start: started });
}

const GROUP_TITLES: Record<TaskGroup, () => string> = {
	get: m.steps_get,
	build: m.steps_build
};

export type TaskBlock = {
	key: string;
	title: string | null;
	/** Indicator families collapse to a summary row; data-preparation blocks
	 *  are short and always open. */
	family: IndicatorFamily | null;
	tasks: WorkflowTaskView[];
};

/** The task list in its blocks, in block order: data preparation's two stages,
 *  or the indicators by family. Tasks without a group
 *  come back as one untitled block. */
export function taskGroups(tasks: ReadonlyArray<WorkflowTaskView>): TaskBlock[] {
	if (!tasks.some((task) => task.group)) {
		return [{ key: 'all', title: null, family: null, tasks: [...tasks] }];
	}
	const families = new Map<string, TaskBlock>();
	for (const task of tasks) {
		if (typeof task.group !== 'object') continue;
		const block = families.get(task.group.family) ?? {
			key: task.group.family,
			title: task.group.label,
			family: task.group,
			tasks: []
		};
		block.tasks.push(task);
		families.set(task.group.family, block);
	}
	if (families.size) return [...families.values()].sort((a, b) => a.family!.rank - b.family!.rank);
	return (Object.keys(GROUP_TITLES) as TaskGroup[])
		.map((group) => ({
			key: group,
			title: GROUP_TITLES[group](),
			family: null,
			tasks: tasks.filter((task) => task.group === group)
		}))
		.filter((block) => block.tasks.length);
}

/** A collapsed family's one-line status: done with how long the family took
 *  (first start to last finish), how far a running one has got, or that it is
 *  waiting. In a phase that has stopped (`halted`) it neither runs nor waits, as
 *  its rows do not: begun, it stopped; not begun, it did not run. */
export function blockStatus(
	tasks: ReadonlyArray<WorkflowTaskView>,
	now: number,
	halted = false
): { icon: TaskIcon; text: string } {
	const done = tasks.filter((task) => task.status === 'succeeded').length;
	if (tasks.some((task) => task.status === 'failed'))
		return { icon: 'failed', text: m.status_stopped() };
	if (done === tasks.length) {
		const starts = tasks
			.map((task) => task.startedAt)
			.filter((v): v is string => !!v)
			.sort();
		const ends = tasks
			.map((task) => task.completedAt)
			.filter((v): v is string => !!v)
			.sort();
		const took =
			starts.length && ends.length
				? runDuration({ startedAt: starts[0], completedAt: ends[ends.length - 1] }, now)
				: null;
		return { icon: 'done', text: took ?? m.status_completed() };
	}
	if (tasks.some((task) => task.status === 'running') || done > 0) {
		return halted
			? { icon: 'cancelled', text: m.status_stopped() }
			: { icon: 'running', text: m.step_count({ done, total: tasks.length }) };
	}
	if (halted || tasks.every((task) => ['skipped', 'cancelled'].includes(task.status))) {
		return { icon: 'skipped', text: m.status_not_run() };
	}
	return { icon: 'queued', text: m.status_queued() };
}

/** What a run was started for, in a few words. */
export function runPurpose(run: {
	scope: string;
	start_phase?: string | null;
	recompute_policy?: string;
	source_update_mode?: string;
}): string {
	if (run.source_update_mode && run.source_update_mode !== 'use_available') return m.run_newer();
	const start = run.start_phase;
	if (run.scope === 'phase_only' || start === 'report_generation')
		return start === 'data_preparation'
			? m.run_purpose_prepare()
			: start === 'indicator_computation'
				? m.run_purpose_compute()
				: m.run_purpose_report();
	if (start === 'indicator_computation') return m.run_purpose_onward();
	return run.recompute_policy === 'always' ? m.run_purpose_full() : m.run_purpose_update();
}

/** A date and time as the run panel prints them. */
export const stamp = (at: number | string): string =>
	new Date(at).toLocaleString(getLocale(), {
		day: 'numeric',
		month: 'short',
		hour: '2-digit',
		minute: '2-digit'
	});

/** When the phases a run executed began, and how long they took together: null while one
 *  is still going, or when none began. */
export function runSpan(phases: ReadonlyArray<Timed>): {
	start: number | null;
	took: string | null;
} {
	const began = phases.filter((phase) => phase.startedAt);
	if (!began.length) return { start: null, took: null };
	const start = Math.min(...began.map((phase) => Date.parse(phase.startedAt!)));
	if (began.some((phase) => !phase.completedAt)) return { start, took: null };
	const end = Math.max(...began.map((phase) => Date.parse(phase.completedAt!)));
	return { start, took: formatElapsed(new Date(start).toISOString(), end) };
}

/** What a phase did, or holds, in one line under its name. */
export function phaseLine(phase: WorkflowPhaseView): string {
	const tasks = phase.tasks ?? [];
	const lost = tasks.filter((task) => task.status === 'failed' || task.status === 'skipped').length;
	const total = phase.stepsTotal || tasks.length;
	if (EXECUTING.has(phase.status))
		return phase.stepsTotal
			? m.run_step({ done: phase.stepsDone ?? 0, total: phase.stepsTotal })
			: runLabel(phase.status);
	if (phase.status === 'failed') {
		const stop = tasks.find((task) => task.status === 'failed');
		return stop ? m.phase_stopped_at({ step: stop.label }) : m.status_stopped();
	}
	if (phase.status !== 'succeeded') return phaseState(phase).label;
	// Done, but what it made is no longer current: that outranks how it was made.
	if (phase.freshness && phase.freshness !== 'current') return freshnessLabel(phase.freshness);
	if (phase.key === 'data_preparation') {
		if (lost && phase.warningCount) return m.phase_steps_missing({ lost, total });
		const unchanged = tasks.filter((task) => task.reused && !task.pinMoved).length;
		return unchanged
			? m.phase_steps_unchanged({ run: tasks.length - unchanged, unchanged })
			: total
				? m.phase_steps({ count: total })
				: '';
	}
	if (phase.key === 'indicator_computation' && total)
		return lost && phase.warningCount
			? m.phase_indicators_missing({ done: tasks.length - lost, lost })
			: m.phase_indicators({ count: total });
	return '';
}
