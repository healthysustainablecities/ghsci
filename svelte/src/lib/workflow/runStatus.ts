// The run in every state, read once: the words, colour, icon and the one action
// the run-status chip shows, and the rows its summary lists. Pure: the source
// supplies `now`; the chip owns only the "run complete" announcement.
import { isWorkflowTerminal } from '#lib/api/workflow.js';
import type { components } from '#lib/api/schema.js';
import type { WorkflowBarAction, WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { barTrack, runView, type TrackCell } from '#lib/components/workflow/runView.js';
import * as m from '#lib/paraglide/messages.js';
import { runProgress } from './progress';
import { affectedLine, runCommandLabel, type Condition } from './vocabulary';

type Analysis = components['schemas']['AnalysisState'];
type Workflow = components['schemas']['WorkflowStateResponse'];

/** A run is going: the analysis says so, or the workflow has not ended. */
export function isRunActive(
	analysis: Analysis | null | undefined,
	workflow: Workflow | null | undefined
): boolean {
	return (
		analysis?.overall_status === 'running' || !!(workflow && !isWorkflowTerminal(workflow.status))
	);
}

/** What the next run would update and check, from the parts that are out of date. */
export function runAffected(analysis: Analysis | null | undefined): string {
	return affectedLine(
		analysis
			? [analysis.map_layers, analysis.indicators, analysis.reports].flatMap(
					(component) => component?.affected ?? []
				)
			: []
	);
}

/** `loading`: the state has not arrived yet, so nothing is said or offered. */
export type RunNotice = { kind: 'capacity' | 'offline' | 'loading'; text: string };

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
	/** Does what the attached action (`RunStatus.ask`) says. */
	onAction?: (kind: RunActionKind) => void | Promise<void>;
	onCheckForUpdates?: () => void | Promise<void>;
	onPhaseAction?: (phaseKey: string) => void | Promise<void>;
	onOpenLog: () => void;
};

/** `report`: only the report is out of date, so only that step runs. */
export type RunActionKind = WorkflowBarAction['kind'] | 'report';

export type RunAsk =
	| (Omit<WorkflowBarAction, 'kind'> & { kind: RunActionKind; href?: undefined })
	| { label: string; kind: 'link'; href: string };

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
	/** The ↻ per phase: not in setup, offline or while running. */
	canRerunPhase: boolean;
	/** Check for updates: once a run has ended, not in setup, offline or while running. */
	canCheckUpdates: boolean;
	/** When the last phase ended (ms since the epoch), or null if none has. */
	lastRunAt: number | null;
	/** The red box's lines: failed steps' reasons, only when failed or partly failed. */
	reasons: string[];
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
					stepsDone: phase.stepsDone
				})),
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
	const ends = phases
		.map((phase) => Date.parse(phase.completedAt ?? ''))
		.filter((time) => !Number.isNaN(time));
	const lastRunAt = ends.length ? Math.max(...ends) : null;
	const stepReasons = phases.flatMap(
		(phase) =>
			phase.tasks
				?.filter((task) => task.status === 'failed' && task.error)
				.map((task) => `${task.label}: ${task.error}`) ?? []
	);
	const locked = { canRerunPhase: false, canCheckUpdates: false };

	const rest = {
		icon: 'dot' as const,
		detail: null,
		percent: null,
		track,
		announce: '',
		canRerunPhase: true,
		canCheckUpdates: lastRunAt !== null,
		lastRunAt,
		reasons: [] as string[]
	};
	const state = (
		condition: Condition,
		headline: string,
		ask: RunAsk | null,
		extra: Partial<RunStatus> = {}
	): RunStatus => ({ ...rest, condition, headline, ask, ...extra });

	if (notice?.kind === 'loading') return state('none', notice.text, null, locked);
	// A run already going keeps its chip: a required field cleared mid-run (the
	// draft autosaves) must not take away Cancel and the progress.
	if (setup && !running)
		return state(
			'attention',
			m.run_bar_setup(),
			{ label: m.run_finish_setup(), kind: 'link', href: setup.href },
			locked
		);
	if (notice?.kind === 'offline') {
		const headline = m.run_bar_offline();
		return state('none', headline, null, {
			icon: 'spinner',
			...locked,
			announce: running ? headline : ''
		});
	}
	if (running && notice?.kind === 'capacity') {
		const headline = m.run_bar_queued();
		return state('busy', headline, cancel, { icon: 'clock', announce: headline, ...locked });
	}
	if (view)
		return state('busy', view.headline, cancel, {
			icon: 'spinner',
			detail: view.stepShort,
			percent: view.percent,
			announce: view.headline,
			...locked
		});
	if (lastStatus === 'cancelled') return state('none', m.run_bar_cancelled(), action);
	const failed = phases.find((phase) => phase.status === 'failed');
	if (failed)
		return state('error', m.run_bar_stopped(), runAgain, {
			reasons: stepReasons.length
				? stepReasons
				: [failed.error ?? m.run_phase_stopped({ phase: failed.label })]
		});
	const compute = phases.find((phase) => phase.key === 'indicator_computation');
	if (compute?.status === 'succeeded' && (compute.warningCount ?? 0) > 0)
		return state('attention', m.run_bar_partial(), runAgain, { reasons: stepReasons });
	if (conditions.has('attention')) {
		// Only the report: the project list calls this project up to date, as its results are.
		const reportOnly = track.every(
			(cell) => cell.condition === (cell.key === 'report_generation' ? 'attention' : 'ok')
		);
		return reportOnly
			? state(
					'attention',
					m.run_bar_report(),
					action && { ...action, label: m.download_update_report(), kind: 'report' }
				)
			: state('attention', m.run_bar_update(), action);
	}
	if (!conditions.has('ok')) return state('none', m.run_bar_never(), action);
	return state('ok', m.run_bar_ready(), null);
}
