import type { AnalysisState } from '#lib/api/analysis.js';
import type { WorkflowState } from '#lib/api/workflow.js';
import type { WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { activePhase } from '#lib/workflow/phase.js';
import { datasetName, phaseName, sentenceCase } from '#lib/workflow/vocabulary.js';

type TimelineInput = {
	workflow: WorkflowState | null;
	detail: WorkflowState | null;
	analysis: AnalysisState | null | undefined;
	indicatorNames: ReadonlyMap<string, string>;
	updating: boolean;
	running: boolean;
};

export type AnalysisWorkflowView = {
	planned: WorkflowPhaseView[];
	timeline: WorkflowPhaseView[];
	currentStepLabel: string | null;
};

function componentRunStatus(status: string | undefined, blocked = false): string {
	if (status === 'running') return 'running';
	if (status === 'failed') return 'failed';
	return blocked ? 'blocked' : 'not_started';
}

function taskLabel(
	kind: string,
	nodeRef: string,
	indicatorNames: ReadonlyMap<string, string>
): string {
	if (kind === 'indicator_compute') return indicatorNames.get(nodeRef) ?? sentenceCase(nodeRef);
	return datasetName(nodeRef);
}

export function buildAnalysisWorkflowView(input: TimelineInput): AnalysisWorkflowView {
	const detailTasks = new Map(
		(input.detail?.phases ?? []).map((phase) => [phase.phase_key, phase.tasks ?? []])
	);
	const planned: WorkflowPhaseView[] = (input.workflow?.phases ?? []).map((phase) => ({
		key: phase.phase_key,
		label: phaseName(phase.phase_key),
		status: phase.status,
		freshness: phase.freshness,
		tasksTotal: phase.tasks_total,
		tasksSucceeded: phase.tasks_succeeded,
		warningCount: phase.warning_count,
		error: phase.error,
		startedAt: phase.started_at,
		completedAt: phase.completed_at,
		tasks: (detailTasks.get(phase.phase_key) ?? []).map((task) => ({
			key: task.task_key,
			label: taskLabel(task.task_kind, task.node_ref, input.indicatorNames),
			status: task.status,
			kind: task.task_kind,
			attempt: task.current_attempt_number,
			startedAt: task.started_at,
			completedAt: task.completed_at,
			error: task.error
		}))
	}));
	const byKey = new Map(planned.map((phase) => [phase.key, phase]));
	const prepare = byKey.get('data_preparation') ?? {
		key: 'data_preparation',
		label: phaseName('data_preparation'),
		status: componentRunStatus(input.analysis?.map_layers.status),
		freshness: input.analysis?.map_layers.status
	};
	const indicators = byKey.get('indicator_computation') ?? {
		key: 'indicator_computation',
		label: phaseName('indicator_computation'),
		status: componentRunStatus(
			input.analysis?.indicators.status,
			input.analysis?.map_layers.status !== 'current'
		),
		freshness: input.analysis?.indicators.status
	};
	const report = byKey.get('report_generation') ?? {
		key: 'report_generation',
		label: phaseName('report_generation'),
		status: 'not_started',
		freshness: 'unavailable'
	};
	const busy = input.updating || input.running;
	const timeline: WorkflowPhaseView[] = [
		{
			...prepare,
			action: {
				label: 'Run data preparation',
				disabled: busy,
				title: 'Run only data preparation; downstream outputs will be invalidated'
			}
		},
		{
			...indicators,
			action: {
				label: 'Run indicator computation',
				disabled: busy || input.analysis?.map_layers.status !== 'current',
				title:
					input.analysis?.map_layers.status === 'current'
						? 'Run only indicator computation; the report will be invalidated'
						: 'Complete data preparation before computing indicators'
			}
		},
		{
			...report,
			action: {
				label: 'Run report generation',
				disabled:
					busy ||
					report.freshness === 'unavailable' ||
					input.analysis?.indicators.status !== 'current',
				title:
					report.freshness === 'unavailable'
						? 'Report generation is not implemented in this version'
						: input.analysis?.indicators.status === 'current'
							? 'Run only report generation'
							: 'Compute indicators before generating a report'
			}
		}
	];
	const current = activePhase(input.workflow?.phases ?? []);
	return {
		planned,
		timeline,
		currentStepLabel: planned.find((step) => step.key === current?.phase_key)?.label ?? null
	};
}
