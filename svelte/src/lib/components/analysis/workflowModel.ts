import type { AnalysisState } from '#lib/api/analysis.js';
import type { components } from '#lib/api/schema.js';
import type { WorkflowState } from '#lib/api/workflow.js';
import type { TaskGroup, WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { topicCard, type Topic } from '#lib/components/indicators/families.js';
import * as m from '#lib/paraglide/messages.js';
import {
	FETCHED_ROLES,
	LOADER_ORDER,
	isDownloadStep,
	loaderRole,
	loaderStepName,
	phaseName,
	sentenceCase,
	sourceName
} from '#lib/workflow/vocabulary.js';

type TimelineInput = {
	workflow: WorkflowState | null;
	detail: WorkflowState | null;
	analysis: AnalysisState | null | undefined;
	/** Each indicator's name, family and run order, from the project catalog —
	 *  readable mid-run, unlike the published results. */
	indicatorCatalog: ReadonlyMap<string, IndicatorCatalogEntry>;
	/** The topics an indicator step is grouped by (`/catalog/enums`). */
	topics: readonly Topic[];
	updating: boolean;
	running: boolean;
};

function componentRunStatus(status: string | undefined, blocked = false): string {
	if (status === 'running') return 'running';
	if (status === 'failed') return 'failed';
	return blocked ? 'blocked' : 'not_started';
}

export type IndicatorCatalogEntry = { name: string; category: string | null; order: number };

function taskLabel(
	kind: string,
	nodeRef: string,
	catalog: ReadonlyMap<string, IndicatorCatalogEntry>
): string {
	if (kind === 'indicator_compute') return catalog.get(nodeRef)?.name ?? sentenceCase(nodeRef);
	return loaderStepName(nodeRef);
}

type DetailTask = components['schemas']['TaskSummary'];

/** Which stage a loader step is in: what comes from outside the app (a download,
 *  the boundary and the custom areas the project names, the satellite images),
 *  or what the app makes from it. */
export function loaderGroup(nodeRef: string): TaskGroup {
	return isDownloadStep(nodeRef) || FETCHED_ROLES.includes(loaderRole(nodeRef)) ? 'get' : 'build';
}

/** Whether a data-preparation step had nothing to do: a download that fetched nothing
 *  because its file was here, or a step whose earlier result was kept as it is
 *  (`rehydrated_noop`). Finding its input in the cache (`artifact_cache_hit`) is not
 *  enough: the step may still have worked for a while on it. */
export function unchangedStep(
	nodeRef: string,
	counters: Readonly<Record<string, number>> | null | undefined
): boolean {
	const count = (name: string) => counters?.[name] ?? 0;
	if (count('bytes_downloaded') || count('artifact_cache_built') || count('artifact_cache_forced'))
		return false;
	return isDownloadStep(nodeRef) || count('rehydrated_noop') > 0;
}

/** The panel's order, not node_ref order: the API sorts by key, which put the
 *  boundary after the population grid. Unknown roles keep their place at the
 *  end. */
function loaderRank(nodeRef: string): number {
	const rank = LOADER_ORDER.indexOf(loaderRole(nodeRef));
	return rank === -1 ? LOADER_ORDER.length : rank;
}

function taskViews(
	tasks: ReadonlyArray<DetailTask>,
	catalog: ReadonlyMap<string, IndicatorCatalogEntry>,
	topics: readonly Topic[]
) {
	const loaders = tasks.every((task) => task.task_kind === 'loader_step');
	// A build step waits on its own source until that download is done.
	const pendingSources = new Set(
		tasks
			.filter((task) => isDownloadStep(task.node_ref) && task.status !== 'succeeded')
			.map((task) => loaderRole(task.node_ref))
	);
	const views = tasks.map((task) => {
		const role = loaderRole(task.node_ref);
		const indicator = task.task_kind === 'indicator_compute';
		const entry = indicator ? catalog.get(task.node_ref) : undefined;
		// Until the topics have loaded, the steps stay ungrouped rather than all
		// under "Other".
		const group = indicator
			? topics.length
				? topicCard(entry?.category, topics)
				: undefined
			: loaders && tasks.length
				? loaderGroup(task.node_ref)
				: undefined;
		return {
			key: task.task_key,
			label: taskLabel(task.task_kind, task.node_ref, catalog),
			status: task.status,
			kind: task.task_kind,
			attempt: task.current_attempt_number,
			startedAt: task.started_at,
			completedAt: task.completed_at,
			error: task.error,
			download: task.download
				? { bytesDone: task.download.bytes_done, bytesTotal: task.download.bytes_total ?? null }
				: null,
			bytesDownloaded: task.performance_json?.counters?.bytes_downloaded ?? null,
			reused: !indicator && unchangedStep(task.node_ref, task.performance_json?.counters),
			pinMoved: (task.performance_json?.counters?.source_pin_moved ?? 0) > 0,
			group,
			waitingOn: group === 'build' && pendingSources.has(role) ? sourceName(role) : null,
			// Producers before the composites that read them, as Settings orders them.
			rank: loaders ? loaderRank(task.node_ref) : (entry?.order ?? Number.MAX_SAFE_INTEGER)
		};
	});
	return views.sort((a, b) => a.rank - b.rank).map(({ rank: _rank, ...view }) => view);
}

export function buildAnalysisWorkflowView(input: TimelineInput): WorkflowPhaseView[] {
	const detailTasks = new Map(
		(input.detail?.phases ?? []).map((phase) => [phase.phase_key, phase.tasks ?? []])
	);
	const planned: WorkflowPhaseView[] = (input.workflow?.phases ?? []).map((phase) => ({
		key: phase.phase_key,
		runId: phase.id,
		label: phaseName(phase.phase_key),
		status: phase.status,
		freshness: phase.freshness,
		stepsTotal: phase.steps_total,
		stepsDone: phase.steps_done,
		warningCount: phase.warning_count,
		error: phase.error,
		startedAt: phase.started_at,
		completedAt: phase.completed_at,
		inRun: phase.in_run,
		tasks: taskViews(detailTasks.get(phase.phase_key) ?? [], input.indicatorCatalog, input.topics)
	}));
	const byKey = new Map(planned.map((phase) => [phase.key, phase]));
	const prepare = byKey.get('data_preparation') ?? {
		key: 'data_preparation',
		label: phaseName('data_preparation'),
		status: componentRunStatus(input.analysis?.map_layers.status),
		freshness: input.analysis?.map_layers.status,
		inRun: false
	};
	const indicators = byKey.get('indicator_computation') ?? {
		key: 'indicator_computation',
		label: phaseName('indicator_computation'),
		status: componentRunStatus(
			input.analysis?.indicators.status,
			input.analysis?.map_layers.status !== 'current'
		),
		freshness: input.analysis?.indicators.status,
		inRun: false
	};
	const report = byKey.get('report_generation') ?? {
		key: 'report_generation',
		label: phaseName('report_generation'),
		status: 'not_started',
		freshness: 'unavailable',
		inRun: false
	};
	const busy = input.updating || input.running;
	return [
		{
			...prepare,
			action: {
				label: m.phase_run_prepare(),
				disabled: busy,
				hint: m.phase_run_prepare_hint()
			}
		},
		{
			...indicators,
			action: {
				label: m.phase_run_compute(),
				disabled: busy || input.analysis?.map_layers.status !== 'current',
				hint:
					input.analysis?.map_layers.status === 'current'
						? m.phase_run_compute_hint()
						: m.phase_run_compute_blocked()
			}
		},
		{
			...report,
			action: {
				label: m.phase_run_report(),
				disabled:
					busy ||
					report.freshness === 'unavailable' ||
					input.analysis?.indicators.status !== 'current',
				hint:
					report.freshness === 'unavailable'
						? m.phase_run_unavailable()
						: input.analysis?.indicators.status === 'current'
							? undefined
							: m.phase_run_report_blocked()
			}
		}
	];
}
