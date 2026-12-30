// The run in every state, read once: the words, colour, icon and the one action
// the top bar's status and the run panel show. Pure.
import { isWorkflowTerminal } from '#lib/api/workflow.js';
import type { components } from '#lib/api/schema.js';
import {
	phaseState,
	type WorkflowBarAction,
	type WorkflowPhaseView
} from '#lib/components/workflow/model.js';
import { runView } from '#lib/components/workflow/runView.js';
import * as m from '#lib/paraglide/messages.js';
import { runProgress } from './progress';
import { affectedLine, loaderRole, type Condition } from './vocabulary';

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

/** Whether figures on screen may not be those of the settings: a run is going, or
 *  the project is not current. */
export const figuresOutdated = (analysis: Analysis | null | undefined, running: boolean): boolean =>
	running || analysis?.overall_status !== 'current';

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
	/** The run or cancel command the server allows now. */
	action: WorkflowBarAction | null;
	/** Whether running again may help a run that failed or left something out: false when
	 *  it is known that it cannot, undefined until its diagnostics are read. */
	retry?: boolean;
	setup: { label: string; href: string } | null;
	notice: RunNotice | null;
	/** The run on screen: 'succeeded' | 'failed' | 'cancelled' | … */
	lastStatus: string | null;
};

/** `report`: that phase alone. */
export type RunActionKind = WorkflowBarAction['kind'] | 'report';

type RunAsk =
	| (Omit<WorkflowBarAction, 'kind'> & { kind: RunActionKind; href?: undefined })
	| { label: string; kind: 'link'; href: string };

export type RunStatus = {
	condition: Condition;
	/** The state's shape; at rest it follows the condition. */
	icon: 'spinner' | 'clock' | 'offline' | null;
	/** The state in a few words, for the top bar. */
	headline: string;
	/** The state as the panel's first sentence. */
	answer: string;
	/** A second thing that is true, or null. */
	also: string | null;
	/** "12 of 49 done" while running, else null. */
	detail: string | null;
	/** The run's progress, 0–100. */
	percent: number | null;
	/** The one action the state asks for, or null. */
	ask: RunAsk | null;
	/** Live-region text. */
	announce: string;
	/** At rest, online and set up: a phase can be run again. */
	canRerunPhase: boolean;
	/** The same, once a run has ended: newer source data can be looked for. */
	canCheckUpdates: boolean;
};

const HEAT = new Set(['heat_season', 'landsat_hot_season', 's2_hot_season', 'urban_heat']);
const GREEN = new Set(['ndvi_year', 'greenness']);

const failedPhase = (phases: RunStatusInput['phases'], keys: readonly string[]) =>
	phases.find((phase) => phase.status === 'failed' && keys.includes(phase.key));

/** Whether a phase that ended well left something out: an optional step failed. */
export const leftOut = (phase: WorkflowPhaseView): boolean =>
	phase.status === 'succeeded' && (phase.warningCount ?? 0) > 0;

/** What a finished run left out, and how many steps: 0 until its steps are read. */
export function missingResults(
	phases: RunStatusInput['phases']
): { what: 'heat' | 'green' | 'indicators' | 'some'; count: number } | null {
	const partial = phases.filter(leftOut);
	if (!partial.length) return null;
	const lost = partial.flatMap(
		(phase) =>
			phase.tasks?.filter((task) => task.status === 'failed' || task.status === 'skipped') ?? []
	);
	const indicators = lost.filter((task) => task.kind === 'indicator_compute').length;
	const roles = lost
		.filter((task) => task.kind !== 'indicator_compute')
		.map((task) => loaderRole(task.key));
	const count = lost.length;
	if (roles.length && !indicators) {
		if (roles.every((role) => HEAT.has(role))) return { what: 'heat', count };
		if (roles.every((role) => GREEN.has(role))) return { what: 'green', count };
	}
	return { what: indicators && !roles.length ? 'indicators' : 'some', count };
}

/** The same, as the run panel's first sentence. */
export function missingAnswer(phases: RunStatusInput['phases']): string | null {
	const missing = missingResults(phases);
	if (!missing) return null;
	if (missing.what === 'heat') return m.run_answer_missing_heat();
	if (missing.what === 'green') return m.run_answer_missing_green();
	return missing.what === 'indicators'
		? m.run_answer_missing_indicators({ count: missing.count })
		: m.run_answer_missing_some();
}

function stoppedAnswer(phases: RunStatusInput['phases']): string {
	if (failedPhase(phases, ['data_preparation'])) return m.run_answer_stopped_prepare();
	if (failedPhase(phases, ['indicator_computation'])) return m.run_answer_stopped_compute();
	return m.run_answer_stopped();
}

/** What an earlier run did, from that run alone: never the project's state today. */
export function runOutcome(
	status: string,
	phases: RunStatusInput['phases']
): { condition: Condition; answer: string } {
	if (status === 'cancelled') return { condition: 'none', answer: m.run_bar_cancelled() };
	if (status === 'failed')
		return failedPhase(phases, ['report_generation'])
			? { condition: 'attention', answer: m.run_answer_report_failed_run() }
			: { condition: 'error', answer: stoppedAnswer(phases) };
	const missing = missingAnswer(phases);
	return missing
		? { condition: 'attention', answer: missing }
		: { condition: 'ok', answer: m.run_answer_finished() };
}

export function runStatus({
	phases,
	running,
	action,
	retry,
	setup,
	notice,
	lastStatus
}: RunStatusInput): RunStatus {
	const state = (
		condition: Condition,
		headline: string,
		ask: RunAsk | null,
		extra: Partial<RunStatus> = {}
	): RunStatus => ({
		condition,
		icon: null,
		headline,
		answer: headline,
		also: null,
		detail: null,
		percent: null,
		ask,
		announce: '',
		canRerunPhase: false,
		canCheckUpdates: false,
		...extra
	});

	if (notice?.kind === 'loading') return state('none', notice.text, null);
	if (notice?.kind === 'offline')
		return state('none', m.run_bar_offline(), null, {
			icon: 'offline',
			announce: running ? m.run_bar_offline() : ''
		});
	// A run already going keeps its status: a required field cleared mid-run (the
	// draft autosaves) must not take away Cancel and the progress.
	const download = phases
		.find(
			(p) =>
				p.key === 'data_preparation' &&
				p.inRun !== false &&
				p.status === (running ? 'running' : 'failed')
		)
		?.tasks?.find((t) => t.requiredDownload && t.status === 'failed');
	const warning = download ? m.run_download_failed({ source: download.label }) : null;
	if (running) {
		const cancel = action?.kind === 'cancel' ? action : null;
		const cancelling = !!cancel?.disabled || phases.some((phase) => phase.status === 'cancelling');
		if (notice?.kind === 'capacity' && !cancelling)
			return state('busy', m.run_bar_queued(), cancel, {
				icon: 'clock',
				announce: m.run_bar_queued()
			});
		const view = runView(runProgress(phases), phases, { cancelling });
		if (warning && !cancelling) {
			const answer = m.run_download_continuing({ failure: warning });
			return state('attention', warning, cancel, {
				answer,
				announce: answer,
				percent: view.percent,
				detail: view.stepShort
			});
		}
		return state('busy', view.headline, cancel, {
			icon: 'spinner',
			detail: cancelling ? null : view.stepShort,
			percent: view.percent,
			announce: view.headline
		});
	}
	if (setup)
		return state('attention', m.run_bar_setup(), {
			label: m.run_finish_setup(),
			kind: 'link',
			href: setup.href
		});

	const conditionOf = (key: string) => {
		const phase = phases.find((one) => one.key === key);
		return phase ? phaseState(phase).condition : 'none';
	};
	const data = conditionOf('data_preparation');
	const indicators = conditionOf('indicator_computation');
	const report = conditionOf('report_generation');
	const never = [data, indicators, report].every((one) => one === 'none');
	const reportFailed = !!failedPhase(phases, ['report_generation']);
	const run = action?.kind === 'run' ? action : null;
	const repair = run && retry ? { ...run, label: m.run_again() } : null;
	const missing = missingAnswer(phases);
	const rest = {
		canRerunPhase: true,
		canCheckUpdates: phases.some((phase) => !!phase.completedAt)
	};

	// Everything that is true, most pressing first. The first one speaks.
	const all: RunStatus[] = [];
	if (
		failedPhase(phases, ['data_preparation', 'indicator_computation']) ||
		(lastStatus === 'failed' && !reportFailed)
	)
		all.push(
			state('error', warning ?? m.run_bar_stopped(), repair, {
				...rest,
				answer: stoppedAnswer(phases)
			})
		);
	else if (lastStatus === 'cancelled')
		all.push(
			state('none', m.run_bar_cancelled(), run && { ...run, label: m.run_command_update() }, rest)
		);
	// A phase that never ran, after or before one that did, needs a run too.
	else if (
		data === 'attention' ||
		indicators === 'attention' ||
		((data === 'none' || indicators === 'none') && !never)
	)
		all.push(state('attention', m.run_bar_update(), run, rest));
	if (missing)
		all.push(state('attention', m.run_bar_partial(), repair, { ...rest, answer: missing }));
	const makeReport = (label: string): RunAsk | null => run && { ...run, label, kind: 'report' };
	if (reportFailed)
		all.push(
			state(
				'attention',
				m.run_bar_report_failed(),
				retry ? makeReport(m.download_make_report()) : null,
				{
					...rest,
					answer: m.run_answer_report_failed()
				}
			)
		);
	else if (report === 'attention')
		all.push(
			state('attention', m.run_bar_report(), makeReport(m.download_update_report()), {
				...rest,
				answer: m.run_answer_report_stale()
			})
		);
	const [first, second] = all;
	if (!first)
		return never
			? state('none', m.run_bar_never(), run, rest)
			: state('ok', m.run_bar_ready(), null, rest);
	// Out of date already covers the report; what is missing is news beside anything.
	const also = second && (second.answer === missing || first.answer === missing);
	return also ? { ...first, also: second.answer } : first;
}
