// Which indicators need a look, from server data: out of date (the analysis
// state's impact preview) or failed (the failed steps of the latest run that
// computed indicators). Pure; the workflow controller derives them.
import type { components } from '#lib/api/schema.js';
import { isWorkflowTerminal, type WorkflowState } from '#lib/api/workflow.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

type Analysis = components['schemas']['AnalysisState'];

/** Indicators the next run recomputes: `indicator:<key>` nodes marked `will_update`. */
export function staleIndicators(analysis: Analysis | null | undefined): Set<string> {
	return new Set(
		(analysis?.indicators.affected ?? [])
			.filter((node) => node.kind === 'indicator' && node.status === 'will_update')
			.map((node) => node.node.replace(/^indicator:/, ''))
	);
}

/** The newest run (history is newest first) whose indicator phase ran and has
 *  ended. A later data-only run does not hide it. */
export function latestIndicatorRun(
	history: readonly WorkflowState[] | null | undefined
): WorkflowState | null {
	return (
		(history ?? []).find((run) =>
			run.phases?.some(
				(phase) =>
					phase.phase_key === 'indicator_computation' &&
					phase.in_run &&
					isWorkflowTerminal(phase.status)
			)
		) ?? null
	);
}

/** The slugs of a run's failed indicator steps (its detail, with task rows). */
export function failedIndicators(run: WorkflowState | null | undefined): Set<string> {
	return new Set(
		(run?.phases ?? [])
			.flatMap((phase) => phase.tasks ?? [])
			.filter((task) => task.task_kind === 'indicator_compute' && task.status === 'failed')
			.map((task) => task.node_ref)
	);
}

/** A list item is marked when its metric key, painted slug or whole-city slug
 *  matches; failed wins over stale. */
export function indicatorMarks(
	metrics: readonly PickableMetric[],
	stale: ReadonlySet<string>,
	failed: ReadonlySet<string>
): Map<string, 'stale' | 'failed'> {
	const marks = new Map<string, 'stale' | 'failed'>();
	for (const metric of metrics) {
		const ids = [metric.key, metric.paint.item.slug, metric.regionSlug].filter(
			(id): id is string => !!id
		);
		if (ids.some((id) => failed.has(id))) marks.set(metric.key, 'failed');
		else if (ids.some((id) => stale.has(id))) marks.set(metric.key, 'stale');
	}
	return marks;
}
