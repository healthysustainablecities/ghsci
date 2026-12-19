// The run in every state, read once: the words, colour, icon and the one action
// the run-status chip shows, and the rows its summary lists. Pure; the chip owns
// time (`now`) and what it announces when a run ends.
import type { WorkflowBarAction, WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { barTrack, runView, type TrackCell } from '#lib/components/workflow/runView.js';
import * as m from '#lib/paraglide/messages.js';
import { runProgress } from './progress';
import { runCommandLabel, type Condition } from './vocabulary';

export type RunNotice = { kind: 'capacity' | 'offline'; text: string };

export type RunStatusInput = {
	phases: ReadonlyArray<WorkflowPhaseView>;
	running: boolean;
	/** From the controller / source. */
	action: WorkflowBarAction | null;
	setup: { label: string; href: string } | null;
	notice: RunNotice | null;
	/** The run on screen: 'succeeded' | 'failed' | 'cancelled' | … */
	lastStatus: string | null;
	now: number;
};

/** What the run-status chip reads: the run, plus what its controls do. */
export type RunStatusSource = RunStatusInput & {
	/** The "what the next run updates" line. */
	affected: string;
	/** Runs or cancels. */
	onAction?: () => void | Promise<void>;
	onCheckForUpdates?: () => void | Promise<void>;
	onPhaseAction?: (phaseKey: string) => void | Promise<void>;
	onOpenLog: () => void;
};

export type RunAsk =
	| (WorkflowBarAction & { href?: undefined })
	| { label: 'Finish setup'; kind: 'link'; href: string };

export type RunStatus = {
	/** Dot colour. */
	condition: Condition;
	icon: 'dot' | 'spinner' | 'clock';
	headline: string;
	/** "12 of 49 done" while running, else null. */
	detail: string | null;
	/** The chip's bottom-edge line. */
	percent: number | null;
	/** The one attached action, or null. */
	ask: RunAsk | null;
	/** Summary rows. */
	track: TrackCell[];
	/** Live-region text. */
	announce: string;
	/** Offline: no ↻, no Check for updates. */
	actionsLocked: boolean;
};

export function runStatus({
	phases,
	running,
	action,
	setup,
	notice,
	lastStatus,
	now
}: RunStatusInput): RunStatus {
	const view = running
		? runView(
				runProgress(phases),
				phases.map((phase) => ({
					key: phase.key,
					startedAt: phase.startedAt,
					completedAt: phase.completedAt,
					stepsTotal: phase.stepsTotal,
					stepsDone: phase.stepsDone,
					stepLabel: phase.tasks?.find((task) => task.status === 'running')?.label
				})),
				now,
				{
					cancelling:
						phases.some((phase) => phase.status === 'cancelling') ||
						(action?.kind === 'cancel' && !!action.disabled)
				}
			)
		: null;
	const track = barTrack(phases, view, now);
	const conditions = new Set(track.map((cell) => cell.condition));
	const cancel = running && action?.kind === 'cancel' ? action : null;
	const runAgain = action && { ...action, label: runCommandLabel('failed') };

	const rest = {
		icon: 'dot' as const,
		detail: null,
		percent: null,
		track,
		announce: '',
		actionsLocked: false
	};
	const state = (
		condition: Condition,
		headline: string,
		ask: RunAsk | null,
		extra: Partial<RunStatus> = {}
	): RunStatus => ({ ...rest, condition, headline, ask, ...extra });

	if (setup)
		return state('attention', m.run_bar_setup(), {
			label: 'Finish setup',
			kind: 'link',
			href: setup.href
		});
	if (notice?.kind === 'offline') {
		const headline = m.run_bar_offline();
		return state('none', headline, null, {
			icon: 'spinner',
			actionsLocked: true,
			announce: running ? headline : ''
		});
	}
	if (running && notice?.kind === 'capacity') {
		const headline = m.run_bar_queued();
		return state('busy', headline, cancel, { icon: 'clock', announce: headline });
	}
	if (view)
		return state('busy', view.headline, cancel, {
			icon: 'spinner',
			detail: view.stepShort,
			percent: view.percent,
			announce: view.headline
		});
	if (lastStatus === 'cancelled') return state('none', m.run_bar_cancelled(), action);
	if (phases.some((phase) => phase.status === 'failed'))
		return state('error', m.run_bar_stopped(), runAgain);
	const compute = phases.find((phase) => phase.key === 'indicator_computation');
	if (compute?.status === 'succeeded' && (compute.warningCount ?? 0) > 0)
		return state('attention', m.run_bar_partial(), runAgain);
	if (conditions.has('attention')) return state('attention', m.run_bar_update(), action);
	if (!conditions.has('ok')) return state('none', m.run_bar_never(), action);
	return state('ok', m.run_bar_ready(), null);
}
