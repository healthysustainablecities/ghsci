import type { AnalysisState } from '#lib/api/analysis.js';
import type { components } from '#lib/api/schema.js';
import type { WorkflowState } from '#lib/api/workflow.js';
import type { TaskGroup, WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { topicCard, type Topic } from '#lib/components/indicators/families.js';
import { activePhase } from '#lib/workflow/phase.js';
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

type AnalysisWorkflowView = {
	timeline: WorkflowPhaseView[];
	currentStepLabel: string | null;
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

/** Whether a data-preparation step finished without fetching or building
 *  anything, from the counters every step records: it reused its earlier result
 *  (`reused_ingestion`) or found its file in the shared cache (`artifact_cache_hit`),
 *  and built nothing new. A download that fetched nothing found its file too.
 *  One rule for every source, downloads and satellite layers alike. */
export function foundAlreadyHere(
	nodeRef: string,
	counters: Readonly<Record<string, number>> | null | undefined
): boolean {
	const count = (name: string) => counters?.[name] ?? 0;
	if (count('bytes_downloaded') || count('artifact_cache_built') || count('artifact_cache_forced'))
		return false;
	return (
		isDownloadStep(nodeRef) || count('reused_ingestion') > 0 || count('artifact_cache_hit') > 0
	);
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
			reused: !indicator && foundAlreadyHere(task.node_ref, task.performance_json?.counters),
			pinMoved: (task.performance_json?.counters?.source_pin_moved ?? 0) > 0,
			group,
			waitingOn: group === 'build' && pendingSources.has(role) ? sourceName(role) : null,
			// Producers before the composites that read them, as Settings orders them.
			rank: loaders ? loaderRank(task.node_ref) : (entry?.order ?? Number.MAX_SAFE_INTEGER)
		};
	});
	return views.sort((a, b) => a.rank - b.rank).map(({ rank: _rank, ...view }) => view);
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
	const timeline: WorkflowPhaseView[] = [
		{
			...prepare,
			action: {
				label: 'Run data preparation',
				disabled: busy,
				hint: 'Only this step. Indicators and the report will need to run again.'
			}
		},
		{
			...indicators,
			action: {
				label: 'Run indicator computation',
				disabled: busy || input.analysis?.map_layers.status !== 'current',
				hint:
					input.analysis?.map_layers.status === 'current'
						? 'Only this step. The report will need to run again.'
						: 'Prepare the data first.'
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
				hint:
					report.freshness === 'unavailable'
						? 'Not available in this version.'
						: input.analysis?.indicators.status === 'current'
							? 'Only this step.'
							: 'Compute the indicators first.'
			}
		}
	];
	const current = activePhase(input.workflow?.phases ?? []);
	return {
		timeline,
		currentStepLabel: planned.find((step) => step.key === current?.phase_key)?.label ?? null
	};
}
